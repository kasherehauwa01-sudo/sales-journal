"""Real PostgreSQL schema31, FK/trigger enforcement and independent transactions."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from contextlib import suppress
from unittest.mock import AsyncMock

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event, func, select, text, update
from sqlalchemy.exc import DBAPIError

from app.config import settings
from app.models import (
    Base,
    RfmSnapshot,
    RfmSnapshotClient,
    RfmSnapshotState,
    RfmRefreshState,
)
from app.services import (
    rfm_snapshot as rfm,
    rfm_retention as retention,
    background_workers as workers,
)
from test_import_control import pg
from test_sales_control import sales_pg
from test_rfm_snapshot import END, seed
import start_backend as launcher


@pytest.fixture
def hardening_pg(sales_pg, monkeypatch):
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).parents[1] / "alembic")
    )
    command.upgrade(config, "20261217_31")
    monkeypatch.setattr(settings, "rfm_cleanup_batch_delay_seconds", 0)
    monkeypatch.setattr(settings, "rfm_cleanup_batch_size", 2)
    monkeypatch.setattr(rfm, "current_date", lambda: END)
    return sales_pg


async def populate(engine, sessions, count=7):
    await seed(sessions)
    ids = []
    for _ in range(count):
        ids.append((await rfm.rebuild_snapshot(engine, as_of=END))["id"])
    return ids


async def counts(sessions):
    async with sessions() as db:
        return (
            await db.scalar(select(func.count()).select_from(RfmSnapshot)),
            await db.scalar(select(func.count()).select_from(RfmSnapshotClient)),
        )


def test_batches_mark_partial_preserve_four_and_forbid_reactivation(hardening_pg):
    _, engine, sessions, _ = hardening_pg

    async def run():
        ids = await populate(engine, sessions)
        first = await retention.cleanup_batch(engine)
        assert first["batch_deleted_clients"] == 2
        assert first["batch_deleted_snapshots"] == 0
        assert await counts(sessions) == (7, 19)
        async with sessions() as db:
            victim = await db.scalar(
                select(RfmSnapshot).where(RfmSnapshot.retiring_at.is_not(None))
            )
            victim_id = victim.id
            assert (
                victim.client_count == 3
            )  # original successful population is immutable metadata
        async with sessions() as db:
            with pytest.raises(DBAPIError, match="cannot_be_active"):
                await db.execute(
                    update(RfmSnapshotState).values(active_snapshot_id=victim_id)
                )
                await db.commit()
        async with sessions() as db:
            with pytest.raises(DBAPIError, match="irreversible"):
                await db.execute(
                    update(RfmSnapshot)
                    .where(RfmSnapshot.id == victim_id)
                    .values(retiring_at=None)
                )
                await db.commit()
        async with sessions() as db:
            with pytest.raises(DBAPIError, match="cannot_retire"):
                await db.execute(
                    update(RfmSnapshot)
                    .where(RfmSnapshot.id == ids[-1])
                    .values(retiring_at=datetime.now(timezone.utc))
                )
                await db.commit()
        while (result := await retention.cleanup_batch(engine))["status"] != "cleaned":
            assert result["batch_deleted_clients"] <= 2
        assert await counts(sessions) == (4, 12)
        async with sessions() as db:
            assert set(await db.scalars(select(RfmSnapshot.id))) == set(ids[-4:])
            assert (await rfm.active_snapshot(db)).id == ids[-1]
            state = await db.get(RfmRefreshState, 1)
            assert (
                state.cleanup_deleted_clients == 9
                and state.cleanup_deleted_snapshots == 3
            )

    asyncio.run(run())


def test_failure_midway_durable_backoff_restart_and_monitoring(
    hardening_pg, monkeypatch
):
    _, engine, sessions, _ = hardening_pg

    async def run():
        ids = await populate(engine, sessions)
        await retention.cleanup_batch(engine)
        saved = await counts(sessions)
        original = retention.delete_client_batch

        async def fail(*args):
            raise RuntimeError("private-sentinel")

        monkeypatch.setattr(retention, "delete_client_batch", fail)
        failed = await retention.cleanup_batch(engine)
        assert failed["status"] == "error" and failed["failure_count"] == 1
        assert (
            failed["last_error"] == "RuntimeError"
            and failed["next_attempt_at"] > failed["last_attempt_at"]
        )
        assert await counts(sessions) == saved
        # Publication proceeds independently while backoff/error survives.
        published = await rfm.rebuild_snapshot(engine, as_of=END)
        async with sessions() as db:
            status = await rfm.refresh_status(db)
            assert (
                status["publication_status"] == "current"
                and status["cleanup_status"] == "error"
            )
            assert status["cleanup"]["failure_count"] == 1
            assert (await rfm.active_snapshot(db)).id == published["id"]
        repeated = await retention.cleanup_batch(engine)
        assert (
            repeated["failure_count"] == 1
            and repeated["last_attempt_at"] == failed["last_attempt_at"]
        )
        await engine.dispose()
        monkeypatch.setattr(retention, "delete_client_batch", original)
        async with sessions() as db:
            state = await db.get(RfmRefreshState, 1)
            state.cleanup_next_attempt_at -= timedelta(hours=2)
            await db.commit()
        assert (await retention.cleanup_batch(engine))["cleanup_status"] == "pending"
        async with sessions() as db:
            state = await db.get(RfmRefreshState, 1)
            assert state.cleanup_last_error is None and state.cleanup_failures == 0
        while (await retention.cleanup_batch(engine))["status"] != "cleaned":
            pass
        assert await counts(sessions) == (4, 12)

    asyncio.run(run())


def test_pacing_shared_by_cleaners_and_publication_between_batches(
    hardening_pg, monkeypatch
):
    _, engine, sessions, _ = hardening_pg

    async def run():
        await populate(engine, sessions)
        monkeypatch.setattr(settings, "rfm_cleanup_batch_delay_seconds", 60)
        first = await retention.cleanup_batch(engine)
        assert first["status"] == "pending"
        assert (await retention.cleanup_batch(engine))["status"] == "waiting"
        new = await asyncio.wait_for(rfm.rebuild_snapshot(engine, as_of=END), 10)
        async with sessions() as db:
            assert (await rfm.active_snapshot(db)).id == new["id"]
            state = await db.get(RfmRefreshState, 1)
            assert state.cleanup_next_attempt_at == first["next_attempt_at"]
            state.cleanup_next_attempt_at -= timedelta(minutes=2)
            await db.commit()
        results = await asyncio.gather(
            retention.cleanup_batch(engine), retention.cleanup_batch(engine)
        )
        assert sum(r.get("batch_deleted_clients", 0) for r in results) <= 2
        assert {r["status"] for r in results} <= {"pending", "busy", "waiting"}

    asyncio.run(run())


def test_cancel_after_delete_keeps_previous_batches_and_retries(hardening_pg):
    _, engine, sessions, _ = hardening_pg

    async def run():
        await populate(engine, sessions)
        await retention.cleanup_batch(engine)
        saved = await counts(sessions)

        def cancel(conn, cursor, statement, params, context, many):
            if statement.startswith("DELETE FROM rfm_snapshot_clients"):
                asyncio.current_task().cancel()

        event.listen(engine.sync_engine, "after_cursor_execute", cancel)
        task = asyncio.create_task(retention.cleanup_batch(engine))
        try:
            with suppress(asyncio.CancelledError):
                await task
            assert task.cancelled()
        finally:
            event.remove(engine.sync_engine, "after_cursor_execute", cancel)
        assert await counts(sessions) == saved
        assert (await retention.cleanup_batch(engine))["status"] == "pending"

    asyncio.run(run())


def test_health_additive_contract_and_worker_degraded_status(hardening_pg, monkeypatch):
    from app.main import app
    from app.database import get_db

    _, engine, sessions, _ = hardening_pg

    async def run():
        await populate(engine, sessions)
        async with sessions() as db:
            state = await db.get(RfmRefreshState, 1)
            state.cleanup_last_error = "57014"
            state.cleanup_failures = 2
            state.cleanup_next_attempt_at = datetime.now(timezone.utc) + timedelta(
                hours=1
            )
            await db.commit()

        async def dep():
            async with sessions() as db:
                yield db

        app.dependency_overrides[get_db] = dep
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                assert (await client.get("/api/health")).json() == {"status": "ok"}
                response = await client.get("/api/health/rfm")
                assert response.status_code == 503
                data = response.json()
                assert (
                    data["publication_status"] == "current"
                    and data["cleanup_status"] == "error"
                )
                assert data["cleanup"]["failure_count"] == 2
            task = asyncio.create_task(
                workers.periodic(
                    "rfm-monitor-probe", lambda: rfm.refresh_tick(engine), interval=3600
                )
            )
            for _ in range(100):
                if (
                    workers.observations.get("rfm-monitor-probe", {}).get("state")
                    == "degraded"
                ):
                    break
                await asyncio.sleep(0.01)
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            # State becomes stopped on cancellation, but the error and phase remain.
            assert workers.observations["rfm-monitor-probe"]["error_code"] == "57014"
            assert (
                workers.observations["rfm-monitor-probe"]["cleanup_status"] == "error"
            )
        finally:
            app.dependency_overrides.pop(get_db, None)

    asyncio.run(run())


def test_migration31_checks_and_partial_retirement_blocks_downgrade(hardening_pg):
    sync, engine, sessions, _ = hardening_pg
    launcher.check_schema(sync, Base.metadata, "20261217_31")
    launcher.check_schema(sync, __import__("sqlalchemy").MetaData(), "20261217_31")

    async def run():
        await populate(engine, sessions)
        await retention.cleanup_batch(engine)

    asyncio.run(run())
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    with pytest.raises(RuntimeError, match="Finish pending"):
        command.downgrade(cfg, "20261116_30")

    async def drain():
        while (await retention.cleanup_batch(engine))["status"] != "cleaned":
            pass

    asyncio.run(drain())
    command.downgrade(cfg, "20261116_30")
    launcher.check_schema(sync, Base.metadata, "20261116_30")
    command.downgrade(cfg, "20261114_29")
    launcher.check_schema(sync, Base.metadata, "20261114_29")
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")
    launcher.check_schema(sync, Base.metadata, "20261217_31")


def test_sql_error_rollback_backoff_doubles_and_success_clears(
    hardening_pg, monkeypatch
):
    _, engine, sessions, _ = hardening_pg

    async def run():
        await populate(engine, sessions)
        saved = await counts(sessions)
        original = retention.delete_client_batch

        async def fail(db, snapshot_id, batch_size):
            await original(db, snapshot_id, batch_size)
            await db.execute(text("SELECT 1 / 0"))

        monkeypatch.setattr(retention, "delete_client_batch", fail)
        for attempt in (1, 2):
            result = await retention.cleanup_batch(engine)
            assert result["status"] == "error" and result["failure_count"] == attempt
            assert result["last_error"] == "22012"
            seconds = (
                result["next_attempt_at"] - result["last_attempt_at"]
            ).total_seconds()
            assert (
                settings.rfm_cleanup_backoff_seconds * 2 ** (attempt - 1)
                <= seconds
                < settings.rfm_cleanup_backoff_seconds * 2 ** (attempt - 1) + 10
            )
            assert await counts(sessions) == saved
            async with sessions() as db:
                state = await db.get(RfmRefreshState, 1)
                state.cleanup_next_attempt_at -= timedelta(hours=2)
                await db.commit()
        monkeypatch.setattr(retention, "delete_client_batch", original)
        result = await retention.cleanup_batch(engine)
        assert result["failure_count"] == 0 and result["last_error"] is None

    asyncio.run(run())


def test_lifespan_holds_runtime_lock_and_awaits_worker_shutdown(
    hardening_pg, monkeypatch
):
    import app.main as main

    _, engine, _, _ = hardening_pg

    async def run():
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def worker():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        monkeypatch.setattr(main, "engine", engine)
        monkeypatch.setattr(main, "background_workers", worker)
        async with main.lifespan(main.app):
            await asyncio.wait_for(started.wait(), 2)
            async with engine.begin() as conn:
                assert not await conn.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:k)"),
                    {"k": launcher.SCHEMA_LOCK},
                )
        assert stopped.is_set()
        async with engine.begin() as conn:
            assert await conn.scalar(
                text("SELECT pg_try_advisory_xact_lock(:k)"),
                {"k": launcher.SCHEMA_LOCK},
            )

    asyncio.run(run())


def test_publication_and_second_cleaner_wait_for_only_one_batch(
    hardening_pg, monkeypatch
):
    _, engine, sessions, _ = hardening_pg

    async def run():
        ids = await populate(engine, sessions)
        entered = asyncio.Event()
        release = asyncio.Event()
        original = retention.delete_client_batch

        async def hold(*args):
            value = await original(*args)
            entered.set()
            await release.wait()
            return value

        monkeypatch.setattr(retention, "delete_client_batch", hold)
        task = asyncio.create_task(retention.cleanup_batch(engine))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            assert (await asyncio.wait_for(retention.cleanup_batch(engine), 3))[
                "status"
            ] == "busy"
            assert (
                await asyncio.wait_for(
                    rfm.rebuild_snapshot(engine, as_of=END, background=True), 3
                )
            )["status"] == "busy"
            async with sessions() as db:
                assert (await rfm.active_snapshot(db)).id == ids[-1]
        finally:
            release.set()
        assert (await task)["batch_deleted_clients"] == 2
        monkeypatch.setattr(retention, "delete_client_batch", original)
        published = await asyncio.wait_for(rfm.rebuild_snapshot(engine, as_of=END), 10)
        while (await retention.cleanup_batch(engine))["status"] != "cleaned":
            pass
        async with sessions() as db:
            assert (await rfm.active_snapshot(db)).id == published["id"]
        assert await counts(sessions) == (4, 12)

    asyncio.run(run())


def test_failed_migration31_rolls_back_ddl_and_retries(hardening_pg):
    from sqlalchemy.engine import Engine
    from psycopg.errors import DivisionByZero

    sync, _, _, _ = hardening_pg
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    command.downgrade(cfg, "20261116_30")

    def fail(conn, cursor, statement, params, context, many):
        if statement.startswith("CREATE FUNCTION rfm_guard_active_snapshot"):
            cursor.execute("SELECT 1 / 0")

    event.listen(Engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(DivisionByZero):
            command.upgrade(cfg, "20261217_31")
    finally:
        event.remove(Engine, "before_cursor_execute", fail)
    launcher.check_schema(sync, Base.metadata, "20261116_30")
    with sync.connect() as conn:
        assert (
            conn.scalar(
                text(
                    "SELECT count(*) FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='rfm_snapshots' AND column_name='retiring_at'"
                )
            )
            == 0
        )
    command.upgrade(cfg, "20261217_31")
    launcher.check_schema(sync, Base.metadata, "20261217_31")


def test_fresh_backend_process_resumes_committed_partial_retirement(hardening_pg):
    import json
    import os
    import subprocess
    import sys

    _, engine, sessions, schema = hardening_pg

    async def prepare():
        await populate(engine, sessions)
        await retention.cleanup_batch(engine)
        assert await counts(sessions) == (7, 19)
        await engine.dispose()

    asyncio.run(prepare())
    code = """
import asyncio, json, os
from sqlalchemy.ext.asyncio import create_async_engine
from app.config import settings
from app.services.rfm_retention import cleanup_tick
async def run():
    engine=create_async_engine(os.environ['DATABASE_URL'], connect_args={'server_settings':{'search_path':os.environ['RFM_TEST_SCHEMA']}})
    settings.rfm_cleanup_batch_size=2
    settings.rfm_cleanup_batch_delay_seconds=0
    try: print(json.dumps(await cleanup_tick(engine),default=str))
    finally: await engine.dispose()
asyncio.run(run())
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parents[1],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).parents[1]),
            "RFM_TEST_SCHEMA": schema,
        },
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    output = json.loads(result.stdout)
    assert output["status"] == "cleaned" and output["deleted_clients"] == 9
    assert asyncio.run(counts(sessions)) == (4, 12)


def test_statement_timeout_persists_error_and_rolls_back_batch(
    hardening_pg, monkeypatch
):
    _, engine, sessions, _ = hardening_pg
    monkeypatch.setattr(settings, "rfm_cleanup_statement_timeout_seconds", 1)

    async def run():
        await populate(engine, sessions)
        saved = await counts(sessions)
        original = retention.delete_client_batch

        async def slow(db, snapshot_id, batch_size):
            await original(db, snapshot_id, batch_size)
            await db.execute(text("SELECT pg_sleep(2)"))

        monkeypatch.setattr(retention, "delete_client_batch", slow)
        result = await retention.cleanup_batch(engine)
        assert result["status"] == "error" and result["last_error"] == "57014"
        assert (
            result["failure_count"] == 1
            and result["next_attempt_at"] > result["last_attempt_at"]
        )
        assert await counts(sessions) == saved
        async with sessions() as db:
            assert (await rfm.refresh_status(db))["cleanup_status"] == "error"

    asyncio.run(run())


def test_health_exposes_worker_error_when_database_cannot_record_it(
    hardening_pg, monkeypatch
):
    from app.main import app
    from app.database import get_db

    _, engine, sessions, _ = hardening_pg

    async def run():
        await populate(engine, sessions)

        async def dep():
            async with sessions() as db:
                yield db

        app.dependency_overrides[get_db] = dep
        monkeypatch.setitem(
            workers.observations,
            "rfm_cleanup",
            {"state": "error", "error_code": "DBAPIError"},
        )
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get("/api/health/rfm")
                assert response.status_code == 503
                data = response.json()
                assert (
                    data["publication_status"] == "current"
                    and data["cleanup_status"] == "error"
                )
                assert data["cleanup_worker_error"] == "DBAPIError"
                assert data["cleanup"]["failure_count"] == 0  # no invented persistence
                while (await retention.cleanup_batch(engine))["status"] != "cleaned":
                    pass
                # A completed cleanup on another process supersedes stale local error.
                assert (await client.get("/api/health/rfm")).status_code == 200
        finally:
            app.dependency_overrides.pop(get_db, None)

    asyncio.run(run())


def test_lifespan_rechecks_revision_under_runtime_lock(hardening_pg, monkeypatch):
    from app import main

    sync_engine, engine, _, _ = hardening_pg
    # The launcher succeeds, then the schema changes before uvicorn starts.
    launcher.check_schema(sync_engine, Base.metadata, "20261217_31")
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).parents[1] / "alembic")
    )
    command.downgrade(config, "20261116_30")

    async def run():
        worker = AsyncMock()
        monkeypatch.setattr(main, "engine", engine)
        monkeypatch.setattr(main, "background_workers", worker)
        actual_revision = launcher.revision

        def revision_under_lock(conn):
            assert conn.scalar(
                text(
                    """
                    SELECT EXISTS (
                      SELECT 1 FROM pg_locks
                      WHERE pid=pg_backend_pid() AND locktype='advisory'
                        AND classid=0 AND objid=:key AND objsubid=1
                        AND mode='ShareLock' AND granted
                    )
                """
                ),
                {"key": launcher.SCHEMA_LOCK},
            )
            return actual_revision(conn)

        monkeypatch.setattr(launcher, "revision", revision_under_lock)
        with pytest.raises(launcher.StartupBlocked, match="revision"):
            async with main.lifespan(main.app):
                pytest.fail("Schema31 runtime started on schema30")
        worker.assert_not_called()
        async with engine.begin() as conn:
            assert await conn.scalar(
                text("SELECT pg_try_advisory_xact_lock(:k)"),
                {"k": launcher.SCHEMA_LOCK},
            )

    asyncio.run(run())


def test_lock_timeout_preserves_rows_and_persists_retry(hardening_pg):
    _, engine, sessions, _ = hardening_pg

    async def run():
        await populate(engine, sessions)
        saved = await counts(sessions)
        async with engine.begin() as blocker:
            await blocker.execute(text("SELECT id FROM rfm_snapshot_state FOR UPDATE"))
            result = await retention.cleanup_batch(engine)

        assert result["status"] == "error" and result["last_error"] == "55P03"
        assert result["failure_count"] == 1
        assert result["next_attempt_at"] > result["last_attempt_at"]
        assert await counts(sessions) == saved
        async with sessions() as db:
            status = await rfm.refresh_status(db)
            assert status["cleanup"]["last_error"] == "55P03"
            assert status["cleanup"]["failure_count"] == 1

    asyncio.run(run())
