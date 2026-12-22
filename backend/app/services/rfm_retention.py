"""One bounded, restartable retirement transaction at a time; never source data."""

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import settings
from app.models import RfmRefreshState, RfmSnapshot, RfmSnapshotClient, RfmSnapshotState

log = logging.getLogger(__name__)
RFM_LOCK = 734190222
cleanup_requested = asyncio.Event()


def cleanup_metadata(state):
    pending = bool(state and state.cleanup_pending)
    error = state.cleanup_last_error if state else None
    return {
        "cleanup_status": "error" if error else "pending" if pending else "idle",
        "cleanup_pending": pending,
        "last_error": error,
        "last_attempt_at": state.cleanup_last_attempt_at if state else None,
        "failure_count": state.cleanup_failures if state else 0,
        "next_attempt_at": state.cleanup_next_attempt_at if state else None,
        "last_success_at": state.cleanup_last_success_at if state else None,
        "deleted_clients": state.cleanup_deleted_clients if state else 0,
        "deleted_snapshots": state.cleanup_deleted_snapshots if state else 0,
        "batches": state.cleanup_batches if state else 0,
    }


async def database_now(db):
    if db.bind.dialect.name == "postgresql":
        return await db.scalar(select(func.clock_timestamp()))
    return datetime.now(timezone.utc)


def aware(value):
    return (
        value.replace(tzinfo=timezone.utc) if value and value.tzinfo is None else value
    )


def victim_query(active_id):
    # A retirement marker is irreversible, and incomplete generations can never
    # re-enter the retained set even if timestamps or the active pointer change.
    retained = (
        select(RfmSnapshot.id)
        .where(RfmSnapshot.id != active_id, RfmSnapshot.retiring_at.is_(None))
        .order_by(RfmSnapshot.calculated_at.desc(), RfmSnapshot.id.desc())
        .limit(3)
        .correlate(None)
    )
    return (
        select(RfmSnapshot)
        .where(RfmSnapshot.id != active_id, RfmSnapshot.id.not_in(retained))
        .order_by(
            RfmSnapshot.retiring_at.asc().nulls_last(),
            RfmSnapshot.calculated_at,
            RfmSnapshot.id,
        )
        .limit(1)
    )


async def delete_client_batch(db, snapshot_id, batch_size):
    keys = (
        select(RfmSnapshotClient.client_key)
        .where(RfmSnapshotClient.snapshot_id == snapshot_id)
        .order_by(RfmSnapshotClient.client_key)
        .limit(batch_size)
    )
    deleted = await db.scalars(
        delete(RfmSnapshotClient)
        .where(
            RfmSnapshotClient.snapshot_id == snapshot_id,
            RfmSnapshotClient.client_key.in_(keys),
            RfmSnapshotClient.snapshot_id.not_in(
                select(RfmSnapshotState.active_snapshot_id)
            ),
        )
        .returning(RfmSnapshotClient.client_key)
    )
    return len(deleted.all())  # bounded by batch_size; actual committed count


async def cleanup_batch(engine):
    """Lock, re-evaluate retention, delete <=N children, commit, unlock.

    SAVEPOINT contains destructive work; on a normal SQL error its rollback keeps
    the outer RFM lock until the error/backoff is committed. A second worker can
    never slip between a failed batch and persistence of its retry deadline.
    Cancellation/connection loss rolls back only this batch; earlier commits stay.
    """
    started = time.monotonic()
    locked = None
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions() as db, db.begin():
            if engine.dialect.name == "postgresql":
                await db.execute(text("SET LOCAL lock_timeout='1s'"))
                await db.execute(
                    text("SELECT set_config('statement_timeout', :timeout, true)"),
                    {"timeout": f"{settings.rfm_cleanup_statement_timeout_seconds}s"},
                )
                if not await db.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": RFM_LOCK}
                ):
                    return {
                        "status": "busy",
                        **cleanup_metadata(await db.get(RfmRefreshState, 1)),
                    }
                await db.execute(
                    text("SET LOCAL application_name='sales-journal:rfm-cleanup'")
                )
            locked = time.monotonic()
            state = await db.get(RfmRefreshState, 1)
            if state is None or not state.cleanup_pending:
                return {"status": "idle", **cleanup_metadata(state)}
            now = await database_now(db)
            if (
                state.cleanup_next_attempt_at
                and aware(state.cleanup_next_attempt_at) > now
            ):
                return {
                    "status": "error" if state.cleanup_last_error else "waiting",
                    **cleanup_metadata(state),
                }
            state.cleanup_last_attempt_at = now
            await db.flush()
            deleted_clients = deleted_snapshots = 0
            try:
                async with db.begin_nested():
                    pointer = await db.scalar(
                        select(RfmSnapshotState)
                        .where(RfmSnapshotState.id == 1)
                        .with_for_update()
                    )
                    if pointer is None:
                        raise RuntimeError("active_snapshot_missing")
                    before = await db.scalar(
                        select(func.count()).select_from(RfmSnapshot)
                    )
                    bytes_before = (
                        await db.scalar(
                            text(
                                "SELECT pg_total_relation_size('rfm_snapshot_clients')"
                            )
                        )
                        if engine.dialect.name == "postgresql"
                        else None
                    )
                    victim = await db.scalar(victim_query(pointer.active_snapshot_id))
                    if victim:
                        if victim.retiring_at is None:
                            victim.retiring_at = now
                            await db.flush()  # trigger also refuses marking an active generation
                        deleted_clients = await delete_client_batch(
                            db, victim.id, settings.rfm_cleanup_batch_size
                        )
                        remaining = await db.scalar(
                            select(RfmSnapshotClient.client_key)
                            .where(RfmSnapshotClient.snapshot_id == victim.id)
                            .limit(1)
                        )
                        if remaining is None:
                            # CASCADE remains as defence, but there are zero children
                            # before deleting a header: no unbounded cascade is invoked.
                            result = await db.execute(
                                delete(RfmSnapshot).where(
                                    RfmSnapshot.id == victim.id,
                                    RfmSnapshot.id != pointer.active_snapshot_id,
                                    RfmSnapshot.id.not_in(
                                        select(RfmSnapshotState.active_snapshot_id)
                                    ),
                                    ~select(RfmSnapshotClient.snapshot_id)
                                    .where(
                                        RfmSnapshotClient.snapshot_id == RfmSnapshot.id
                                    )
                                    .exists(),
                                )
                            )
                            deleted_snapshots = result.rowcount
                    pending = (
                        await db.scalar(victim_query(pointer.active_snapshot_id))
                    ) is not None
                state.cleanup_pending = pending
                state.cleanup_last_error = None
                state.cleanup_failures = 0
                state.cleanup_batches += 1
                state.cleanup_deleted_clients += deleted_clients
                state.cleanup_deleted_snapshots += deleted_snapshots
                finished = await database_now(db)
                state.cleanup_next_attempt_at = (
                    finished
                    + timedelta(seconds=settings.rfm_cleanup_batch_delay_seconds)
                    if pending
                    else None
                )
                state.cleanup_last_success_at = finished
                result = {
                    "status": "pending" if pending else "cleaned",
                    **cleanup_metadata(state),
                    "batch_deleted_clients": deleted_clients,
                    "batch_deleted_snapshots": deleted_snapshots,
                    "bytes_before": bytes_before,
                    "bytes_after": (
                        await db.scalar(
                            text(
                                "SELECT pg_total_relation_size('rfm_snapshot_clients')"
                            )
                        )
                        if engine.dialect.name == "postgresql"
                        else None
                    ),
                    "snapshots_before": before,
                    "snapshots_after": before - deleted_snapshots,
                }
            except Exception as error:
                state.cleanup_failures += 1
                sqlstate = getattr(getattr(error, "orig", None), "sqlstate", None)
                state.cleanup_last_error = (
                    str(sqlstate) if sqlstate else type(error).__name__
                )[:64]
                delay = min(
                    settings.rfm_cleanup_backoff_max_seconds,
                    settings.rfm_cleanup_backoff_seconds
                    * (2 ** min(state.cleanup_failures - 1, 16)),
                )
                state.cleanup_next_attempt_at = await database_now(db) + timedelta(
                    seconds=delay
                )
                result = {
                    "status": "error",
                    **cleanup_metadata(state),
                    "error_code": state.cleanup_last_error,
                }
        # Log success/counts only after the outer transaction commits.
        result["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
        result["lock_held_ms"] = round((time.monotonic() - locked) * 1000, 3)
        if result["status"] == "error":
            log.error("RFM cleanup failure %s", result)
        else:
            log.info("RFM cleanup batch %s", result)
        return result
    except asyncio.CancelledError:
        log.warning(
            "RFM cleanup batch cancelled duration_ms=%.3f",
            (time.monotonic() - started) * 1000,
        )
        raise
    except Exception:
        # An unavailable DB/failed commit cannot persist its own error reliably.
        # Never fabricate a saved failure_count. Surface it to the worker/health.
        log.exception("RFM cleanup transaction unavailable")
        raise


async def cleanup_tick(engine):
    started = time.monotonic()
    result = {"status": "idle"}
    initial_count = None
    for _ in range(settings.rfm_cleanup_max_batches_per_tick):
        result = await cleanup_batch(engine)
        if initial_count is None:
            initial_count = result.get("snapshots_before")
        if (
            result["status"] != "pending"
            or time.monotonic() - started >= settings.rfm_cleanup_budget_seconds
        ):
            break
        # No transaction, connection or advisory lock held during this pause.
        await asyncio.sleep(settings.rfm_cleanup_batch_delay_seconds)
    if initial_count is not None:
        result["snapshots_before"] = initial_count
    return result
