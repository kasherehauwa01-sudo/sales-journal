"""Build off the request path; immutable generations survive worker restarts."""

import asyncio
import logging
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import and_, delete, func, insert, literal, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import settings
from app.models import (
    RfmSnapshot,
    RfmSnapshotClient,
    RfmSnapshotState,
    RfmRefreshState,
    SalesSourceState,
    ImportBatch,
)
from app.services.rfm import SegmentSettings, enrich
from app.services.rfm_data import rfm_rows
from app.services.source_control import SOURCE_LOCK

log = logging.getLogger(__name__)
RFM_LOCK = 734190222
ALGORITHM_VERSION = 1
refresh_requested = asyncio.Event()


def current_date():
    return datetime.now(ZoneInfo(settings.autoload_timezone)).date()


def snapshot_period(end: date) -> tuple[date, date]:
    # JS Date.setMonth(currentMonth - 12): Feb 29 overflows to March 1.
    start = date(end.year - 1, end.month, 1) + timedelta(days=end.day - 1)
    return start, end


def metadata(snapshot):
    return {
        name: getattr(snapshot, name)
        for name in (
            "id",
            "period_from",
            "period_to",
            "calculated_at",
            "client_count",
            "duration_ms",
            "algorithm_version",
        )
    }


async def active_snapshot(db):
    return await db.scalar(
        select(RfmSnapshot)
        .join(RfmSnapshotState, RfmSnapshotState.active_snapshot_id == RfmSnapshot.id)
        .where(RfmSnapshotState.id == 1)
    )


def client_values(row, snapshot_id):
    fields = {c.name for c in RfmSnapshotClient.__table__.columns} - {
        "snapshot_id",
        "metrics",
    }
    values = {name: row[name] for name in fields}
    values["monetary"] = Decimal(str(row.get("_monetary", row["monetary"])))
    values["average_check"] = Decimal(
        str(row.get("_average_check", row["average_check"]))
    )
    # Product metrics intentionally absent rather than falsely claiming zero.
    excluded = fields | {"purchase_dates", "units", "unique_products"}
    values.update(
        snapshot_id=snapshot_id,
        metrics={
            k: v.isoformat() if isinstance(v, date) else v
            for k, v in row.items()
            if k not in excluded and not k.startswith("_")
        },
    )
    return values


async def rebuild_snapshot(engine, *, as_of=None, coalesce=False, background=False):
    """Serialize workers and exclude source writes using the existing source lock.

    Waiting (rather than dropping a busy import trigger) guarantees that the last
    completed import is included. Overlapping requests can reuse the same build.
    No generation is visible until its rows and active pointer commit together.
    """
    started = time.monotonic()
    requested_at = datetime.now(timezone.utc)
    start, end = snapshot_period(as_of or current_date())
    version = str(uuid4())
    log.info(
        "RFM rebuild start snapshot=%s period_from=%s period_to=%s", version, start, end
    )
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            async with db.begin():
                # Both locks live on this transaction's connection. No pooled
                # connections are held just to own locks during calculation.
                if engine.dialect.name == "postgresql":
                    if background:
                        await db.execute(text("SET LOCAL lock_timeout='1s'"))
                        await db.execute(text("SET LOCAL statement_timeout='300s'"))
                        for key in (RFM_LOCK, SOURCE_LOCK):
                            if not await db.scalar(
                                text("SELECT pg_try_advisory_xact_lock(:key)"),
                                {"key": key},
                            ):
                                return {"status": "busy"}
                    else:
                        await db.execute(
                            text("SELECT pg_advisory_xact_lock(:key)"),
                            {"key": RFM_LOCK},
                        )
                        await db.execute(
                            text("SELECT pg_advisory_xact_lock(:key)"),
                            {"key": SOURCE_LOCK},
                        )
                previous = await active_snapshot(db)
                signature = await source_signature(db)
                if background and not await observe_refresh(
                    db, previous, signature, end
                ):
                    return {
                        "status": (
                            "current"
                            if snapshot_current(previous, signature, end)
                            else "pending"
                        )
                    }
                from app.services.product_analytics_runtime import ensure_headroom

                ensure_headroom()
                if (
                    coalesce
                    and previous
                    and previous.period_from == start
                    and previous.period_to == end
                    and previous.algorithm_version == ALGORITHM_VERSION
                    and previous.calculated_at >= requested_at
                    and previous.boundaries.get("_refresh_source") == signature
                ):
                    log.info("RFM rebuild coalesced snapshot=%s", previous.id)
                    return metadata(previous)
                rows = await rfm_rows(db, start, end, None, include_products=False)
                ensure_headroom()
                from app.services.async_resources import run_blocking

                rows, boundaries = await run_blocking(
                    enrich, rows, end, SegmentSettings()
                )
                # Internal provenance only; existing R/F/M boundary keys and all
                # client metrics/periods remain untouched. Old snapshots stay readable.
                boundaries = dict(boundaries, _refresh_source=signature)
                if len({r["client_key"] for r in rows}) != len(rows):
                    raise ValueError("Duplicate RFM client keys")
                snapshot = RfmSnapshot(
                    id=version,
                    period_from=start,
                    period_to=end,
                    calculated_at=datetime.now(timezone.utc),
                    client_count=len(rows),
                    duration_ms=0,
                    algorithm_version=ALGORITHM_VERSION,
                    boundaries=boundaries,
                )
                db.add(snapshot)
                await db.flush()
                for offset in range(0, len(rows), 1000):
                    ensure_headroom()
                    await db.execute(
                        insert(RfmSnapshotClient),
                        [
                            client_values(r, version)
                            for r in rows[offset : offset + 1000]
                        ],
                    )
                actual = await db.scalar(
                    select(func.count())
                    .select_from(RfmSnapshotClient)
                    .where(RfmSnapshotClient.snapshot_id == version)
                )
                if actual != len(rows):
                    raise ValueError("Incomplete RFM snapshot")
                state = await db.get(RfmSnapshotState, 1)
                if state:
                    state.active_snapshot_id = version
                else:
                    db.add(RfmSnapshotState(id=1, active_snapshot_id=version))
                snapshot.calculated_at = datetime.now(timezone.utc)
                snapshot.duration_ms = round((time.monotonic() - started) * 1000)
                refresh = await refresh_state(db)
                refresh.cleanup_pending = True
            result = metadata(snapshot)
        log.info(
            "RFM rebuild success snapshot=%s period_from=%s period_to=%s clients=%s duration_ms=%s",
            version,
            start,
            end,
            result["client_count"],
            result["duration_ms"],
        )
    except BaseException as error:
        log.warning(
            "RFM rebuild failure snapshot=%s reason=%s duration_ms=%s",
            version,
            (
                "cancelled"
                if isinstance(error, asyncio.CancelledError)
                else type(error).__name__
            ),
            round((time.monotonic() - started) * 1000),
        )
        raise
    # Publication is already committed; cleanup cancellation/failure cannot be
    # reported as a failed calculation or roll it back. Intent survives either.
    await cleanup_snapshots(engine)
    return result


async def source_signature(db):
    # Small existing metadata, NEVER a scan of sales/sale_items. added_rows is
    # committed with each inserted sale, including a crash before import finish.
    revision = await db.scalar(
        select(SalesSourceState.source_revision).where(SalesSourceState.id == 1)
    )
    total, upper = (
        await db.execute(
            select(
                func.coalesce(func.sum(ImportBatch.added_rows), 0),
                func.coalesce(func.max(ImportBatch.id), 0),
            )
        )
    ).one()
    return {
        "revision": int(revision or 0),
        "added_rows": int(total),
        "upper_batch": int(upper),
    }


def snapshot_current(previous, signature, end):
    return bool(
        previous
        and previous.period_to == end
        and previous.period_from == snapshot_period(end)[0]
        and previous.algorithm_version == ALGORITHM_VERSION
        and previous.boundaries.get("_refresh_source") == signature
    )


def refresh_due(previous, signature, end, *, now=None):
    if snapshot_current(previous, signature, end):
        return False
    if previous is None:
        return True
    calculated = previous.calculated_at
    if calculated.tzinfo is None:
        calculated = calculated.replace(tzinfo=timezone.utc)
    return (
        (now or datetime.now(timezone.utc)) - calculated
    ).total_seconds() >= settings.rfm_refresh_min_seconds


async def rebuild_after_sales_update(engine):
    # Existing import/deletion transactions already persist the source change.
    # A wake-up is only an optimisation; restart/multiple workers use DB provenance.
    refresh_requested.set()


async def refresh_tick(engine):
    from app.services.product_analytics_runtime import heavy_operation

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    # Retry only an intent committed by a successful publication. An upgrade or
    # startup with legacy snapshots alone must never trigger deletion.
    await cleanup_snapshots(engine)
    async with sessions() as db, db.begin():
        if engine.dialect.name == "postgresql":
            await db.execute(text("SET LOCAL statement_timeout='5s'"))
            await db.execute(text("SET LOCAL lock_timeout='1s'"))
            if not await db.scalar(
                text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": RFM_LOCK}
            ):
                return {"status": "busy"}
        previous = await active_snapshot(db)
        signature = await source_signature(db)
        due = await observe_refresh(db, previous, signature, current_date())
    if not due:
        return {
            "status": (
                "current"
                if snapshot_current(previous, signature, current_date())
                else "pending"
            )
        }
    # Preserve the existing global process memory guard; locks inside the builder
    # are nonblocking so an active import cannot hold this lane/DB transaction open.
    async with heavy_operation():
        async with asyncio.timeout(settings.rfm_refresh_timeout_seconds):
            result = await rebuild_snapshot(engine, coalesce=True, background=True)
            return (
                {"status": "current", "snapshot": result} if "id" in result else result
            )


async def refresh_status(db):
    previous = await active_snapshot(db)
    signature = await source_signature(db)
    rebuilding = False
    if db.bind.dialect.name == "postgresql":
        rebuilding = bool(
            await db.scalar(
                text(
                    "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) AND classid=0 AND objsubid=1 AND objid=:key AND mode='ExclusiveLock' AND granted)"
                ),
                {"key": RFM_LOCK},
            )
        )
    return {
        "state": (
            "rebuilding"
            if rebuilding
            else (
                "current"
                if snapshot_current(previous, signature, current_date())
                else "pending"
            )
        ),
        "calculated_at": previous.calculated_at if previous else None,
        "duration_ms": previous.duration_ms if previous else None,
    }


async def lookup_client(db, name):
    started = time.monotonic()
    # Use the exact same PostgreSQL normalization as the population query.
    key = func.lower(func.trim(literal(name)))
    result = (
        await db.execute(
            select(RfmSnapshot, RfmSnapshotClient)
            .join(
                RfmSnapshotState, RfmSnapshotState.active_snapshot_id == RfmSnapshot.id
            )
            .outerjoin(
                RfmSnapshotClient,
                and_(
                    RfmSnapshotClient.snapshot_id == RfmSnapshot.id,
                    RfmSnapshotClient.client_key == key,
                ),
            )
            .where(RfmSnapshotState.id == 1)
        )
    ).first()
    log.info(
        "RFM lookup status=%s duration_ms=%.3f",
        "unavailable" if result is None else "hit" if result[1] else "miss",
        (time.monotonic() - started) * 1000,
    )
    return result if result else (None, None)


async def refresh_state(db):
    # Callers serialize creation/updates with RFM_LOCK, including publication.
    state = await db.get(RfmRefreshState, 1)
    if state is None:
        state = RfmRefreshState(id=1, cleanup_pending=False)
        db.add(state)
        await db.flush()
    return state


async def observe_refresh(db, previous, signature, end):
    """Wait for a durable quiet window, not merely an old last calculation.

    All upload batches are queued together, FTP creates them one at a time, and
    independent requests may overlap. Progress/status changes reset the window.
    Status alone never blocks forever: orphan queued/processing rows survive a
    crash. Live imports are additionally excluded by SOURCE_LOCK in the builder.
    """
    activity = (
        await db.execute(
            select(
                func.count().filter(ImportBatch.status == "queued"),
                func.count().filter(ImportBatch.status == "processing"),
                func.coalesce(func.sum(ImportBatch.processed_rows), 0),
                func.max(ImportBatch.started_at),
                func.max(ImportBatch.finished_at),
            )
        )
    ).one()
    observed = {
        "source": signature,
        "period_to": end.isoformat(),
        "algorithm": ALGORITHM_VERSION,
        "activity": [str(value) for value in activity],
    }
    state = await refresh_state(db)
    now = datetime.now(timezone.utc)
    if state.observed != observed or state.stable_since is None:
        state.observed = observed
        state.stable_since = now
        return False
    since = state.stable_since
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    return (
        now - since
    ).total_seconds() >= settings.rfm_refresh_min_seconds and refresh_due(
        previous, signature, end, now=now
    )


async def cleanup_snapshots(engine):
    """Retryable, separately committed retention; never invalidates publication.

    RFM_LOCK serializes selection/deletion with builders and other cleaners.
    Also lock the active pointer and explicitly exclude it in the DELETE. Its
    RESTRICT FK is the final guard; client rows are removed by their CASCADE FK.
    """
    started = time.monotonic()
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db, db.begin():
            if engine.dialect.name == "postgresql":
                await db.execute(text("SET LOCAL lock_timeout='1s'"))
                await db.execute(text("SET LOCAL statement_timeout='300s'"))
                if not await db.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": RFM_LOCK}
                ):
                    return {"status": "busy"}
            refresh = await db.get(RfmRefreshState, 1)
            if refresh is None or not refresh.cleanup_pending:
                return {"status": "idle"}
            state = await db.scalar(
                select(RfmSnapshotState)
                .where(RfmSnapshotState.id == 1)
                .with_for_update()
            )
            if state is None:
                return {"status": "pending"}
            snapshots = (
                await db.execute(
                    select(RfmSnapshot.id, RfmSnapshot.client_count).order_by(
                        RfmSnapshot.calculated_at.desc(), RfmSnapshot.id.desc()
                    )
                )
            ).all()
            previous = [row for row in snapshots if row.id != state.active_snapshot_id]
            obsolete = previous[3:]

            async def size():
                if engine.dialect.name == "postgresql":
                    return await db.scalar(
                        text("SELECT pg_total_relation_size('rfm_snapshot_clients')")
                    )
                return None

            before_bytes = await size()
            if obsolete:
                await db.execute(
                    delete(RfmSnapshot).where(
                        RfmSnapshot.id.in_([row.id for row in obsolete]),
                        RfmSnapshot.id != state.active_snapshot_id,
                        ~RfmSnapshot.id.in_(
                            select(RfmSnapshotState.active_snapshot_id)
                        ),
                    )
                )
            after_bytes = await size()
            refresh.cleanup_pending = False
            result = {
                "status": "cleaned",
                "snapshots_before": len(snapshots),
                "snapshots_after": len(snapshots) - len(obsolete),
                "deleted_snapshots": len(obsolete),
                # Immutable populations were count-validated at publication.
                # Avoid a second scan of millions of rows just for logging.
                "deleted_clients": sum(row.client_count for row in obsolete),
                "bytes_before": before_bytes,
                "bytes_after": after_bytes,
            }
        result["duration_ms"] = round((time.monotonic() - started) * 1000)
        log.info("RFM cleanup success %s", result)
        return result
    except asyncio.CancelledError:
        log.warning(
            "RFM cleanup cancelled duration_ms=%s",
            round((time.monotonic() - started) * 1000),
        )
        raise
    except Exception as error:
        log.error(
            "RFM cleanup failure reason=%s duration_ms=%s",
            type(error).__name__,
            round((time.monotonic() - started) * 1000),
        )
        return {"status": "error"}
