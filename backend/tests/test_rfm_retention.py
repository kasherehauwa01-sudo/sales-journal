"""Real PostgreSQL locks, transactions and FK cascades in isolated schemas."""

import asyncio
import logging
from datetime import timedelta

import pytest
from sqlalchemy import event, func, select, text

from app.models import (
    ImportBatch,
    RfmSnapshot,
    RfmSnapshotClient,
    RfmSnapshotState,
    RfmRefreshState,
    Sale,
    SaleItem,
)
from app.services import rfm_snapshot as rfm
from app.services.sales_revision import changed
from test_rfm_snapshot import database, seed, END
from test_import_control import pg
from test_sales_control import sales_pg


@pytest.fixture(autouse=True)
def no_cleanup_pause(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "rfm_cleanup_batch_delay_seconds", 0)


async def expire_window(sessions):
    async with sessions() as db:
        state = await db.get(RfmRefreshState, 1)
        state.stable_since -= timedelta(seconds=601)
        snapshot = await rfm.active_snapshot(db)
        if snapshot:
            snapshot.calculated_at -= timedelta(seconds=601)
        await db.commit()


def test_sequential_independent_and_orphan_imports_restart(monkeypatch):
    async def run():
        async with database() as (engine, sessions):
            await seed(sessions)
            monkeypatch.setattr(rfm, "current_date", lambda: END)
            await rfm.rebuild_snapshot(engine, as_of=END)
            original = rfm.rfm_rows
            calls = 0

            async def counted(*a, **kw):
                nonlocal calls
                calls += 1
                return await original(*a, **kw)

            monkeypatch.setattr(rfm, "rfm_rows", counted)
            # Upload queues all files; independent requests can add their own batches.
            async with sessions() as db:
                for i in range(2, 5):
                    db.add(
                        ImportBatch(id=i, filename=str(i), file_size=1, status="queued")
                    )
                previous = await rfm.active_snapshot(db)
                previous.calculated_at -= timedelta(days=1)
                await db.commit()
            for i in range(2, 5):
                async with sessions() as db:
                    batch = await db.get(ImportBatch, i)
                    batch.status = "completed"
                    batch.added_rows = batch.processed_rows = 1
                    await changed(db)
                    await db.commit()
                await rfm.rebuild_after_sales_update(engine)
                assert (await rfm.refresh_tick(engine))["status"] == "pending"
                assert calls == 0  # Old snapshot age must not bypass debounce.
            await expire_window(sessions)
            # Restart loses every in-memory signal and connection.
            monkeypatch.setattr(rfm, "refresh_requested", asyncio.Event())
            await engine.dispose()
            assert (await rfm.refresh_tick(engine))["status"] == "current"
            assert calls == 1
            assert (await rfm.refresh_tick(engine))["status"] == "current"
            assert calls == 1
            # A later standalone partial import must not be lost or blocked by
            # a permanently processing row left after an abrupt process death.
            async with sessions() as db:
                db.add(
                    ImportBatch(
                        id=5,
                        filename="orphan",
                        file_size=1,
                        status="processing",
                        added_rows=1,
                        processed_rows=1,
                    )
                )
                await db.commit()
            assert (await rfm.refresh_tick(engine))["status"] == "pending"
            await expire_window(sessions)
            assert (await rfm.refresh_tick(engine))["status"] == "current"
            assert calls == 2

    asyncio.run(run())


def test_retention_cascade_and_active_older_than_history(monkeypatch, caplog):
    async def run():
        async with database() as (engine, sessions):
            await seed(sessions)
            ids = []
            with caplog.at_level(logging.INFO):
                for _ in range(7):
                    ids.append((await rfm.rebuild_snapshot(engine, as_of=END))["id"])
                    await rfm.cleanup_snapshots(engine)
            async with sessions() as db:
                assert set(await db.scalars(select(RfmSnapshot.id))) == set(ids[-4:])
                assert set(
                    await db.scalars(select(RfmSnapshotClient.snapshot_id).distinct())
                ) == set(ids[-4:])
                assert (await rfm.active_snapshot(db)).id == ids[-1]
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshotClient))
                    == 12
                )
                assert await db.scalar(select(func.count()).select_from(Sale)) == 7
                assert await db.scalar(select(func.count()).select_from(SaleItem)) == 5
                assert (
                    await db.scalar(select(func.count()).select_from(ImportBatch)) == 1
                )
            assert "deleted_clients" in caplog.text and "bytes_before" in caplog.text
            # Selection must protect active even if it is not one of newest four.
            real_cleanup = rfm.cleanup_snapshots

            async def postpone(*a):
                return {"status": "busy"}

            monkeypatch.setattr(rfm, "cleanup_snapshots", postpone)
            for _ in range(3):
                ids.append((await rfm.rebuild_snapshot(engine, as_of=END))["id"])
            async with sessions() as db:
                state = await db.get(RfmSnapshotState, 1)
                state.active_snapshot_id = ids[3]
                await db.commit()
            result = await real_cleanup(engine)
            assert result["snapshots_before"] == 7 and result["snapshots_after"] == 4
            async with sessions() as db:
                assert set(await db.scalars(select(RfmSnapshot.id))) == {
                    ids[3],
                    *ids[-3:],
                }
                assert (await rfm.active_snapshot(db)).id == ids[3]
            assert (await real_cleanup(engine))["status"] == "idle"

    asyncio.run(run())


def test_cleanup_error_publication_restart_retry_and_no_startup_deletion(
    monkeypatch, caplog
):
    async def run():
        async with database() as (engine, sessions):
            await seed(sessions)
            real_cleanup = rfm.cleanup_snapshots

            async def postpone(*a):
                return {"status": "busy"}

            monkeypatch.setattr(rfm, "cleanup_snapshots", postpone)
            for _ in range(5):
                await rfm.rebuild_snapshot(engine, as_of=END)
            async with sessions() as db:
                state = await db.get(RfmRefreshState, 1)
                state.cleanup_pending = False  # Existing legacy history on upgrade.
                await db.commit()
            monkeypatch.setattr(rfm, "cleanup_snapshots", real_cleanup)
            monkeypatch.setattr(rfm, "current_date", lambda: END)
            assert (await rfm.refresh_tick(engine))["status"] == "current"
            async with sessions() as db:
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshot)) == 5
                )

            def fail(conn, cursor, statement, parameters, context, executemany):
                if statement.startswith("DELETE FROM rfm_snapshots"):
                    raise RuntimeError("injected cleanup failure")

            event.listen(engine.sync_engine, "before_cursor_execute", fail)
            try:
                built = await rfm.rebuild_snapshot(engine, as_of=END)
                assert (await rfm.cleanup_snapshots(engine))["status"] == "error"
            finally:
                event.remove(engine.sync_engine, "before_cursor_execute", fail)
            assert "RFM cleanup failure" in caplog.text and "RuntimeError" in caplog.text
            async with sessions() as db:
                assert (await rfm.active_snapshot(db)).id == built["id"]
                assert (await db.get(RfmRefreshState, 1)).cleanup_pending
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshot)) == 6
                )
            await engine.dispose()
            # Independent cleanup lane resumes the persisted intent after backoff.
            async with sessions() as db:
                state = await db.get(RfmRefreshState, 1)
                state.cleanup_next_attempt_at -= timedelta(seconds=3601)
                await db.commit()
            await rfm.cleanup_snapshots(engine)
            async with sessions() as db:
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshot)) == 4
                )
                assert not (await db.get(RfmRefreshState, 1)).cleanup_pending
                assert (await rfm.active_snapshot(db)).id == built["id"]

    asyncio.run(run())


def test_concurrent_builders_and_cleaners_preserve_retention():
    async def run():
        async with database() as (engine, sessions):
            await seed(sessions)
            # Each invocation uses a separate DB transaction/connection, as workers do.
            await asyncio.wait_for(
                asyncio.gather(
                    *(rfm.rebuild_snapshot(engine, as_of=END) for _ in range(8))
                ),
                30,
            )
            await asyncio.gather(*(rfm.cleanup_snapshots(engine) for _ in range(4)))
            async with sessions() as db:
                active = await rfm.active_snapshot(db)
                assert active is not None
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshot)) == 4
                )
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshotClient))
                    == 12
                )
                assert await db.get(RfmSnapshotClient, (active.id, "альфа")) is not None
                for key in (rfm.RFM_LOCK, rfm.SOURCE_LOCK):
                    assert await db.scalar(
                        text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": key}
                    )

    asyncio.run(run())


def test_separate_processes_serialize_publication_and_cleanup():
    import os
    import sys

    async def run():
        async with database() as (engine, sessions):
            await seed(sessions)
            async with sessions() as db:
                schema = await db.scalar(text("SELECT current_schema()"))
            code = """
import asyncio, os
from datetime import date
from sqlalchemy.ext.asyncio import create_async_engine
from app.services.rfm_snapshot import rebuild_snapshot, cleanup_snapshots
async def run():
    engine = create_async_engine(os.environ['RFM_TEST_DATABASE_URL'], connect_args={'server_settings': {'search_path': os.environ['RFM_TEST_SCHEMA']}})
    try:
        for _ in range(2):
            await rebuild_snapshot(engine, as_of=date(2026,10,15))
        await cleanup_snapshots(engine)
    finally:
        await engine.dispose()
asyncio.run(run())
"""

            async def worker():
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-c",
                    code,
                    env={**os.environ, "RFM_TEST_SCHEMA": schema},
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    out, err = await asyncio.wait_for(process.communicate(), 40)
                    assert process.returncode == 0, err.decode()
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()

            await asyncio.gather(*(worker() for _ in range(3)))
            await rfm.cleanup_snapshots(engine)
            async with sessions() as db:
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshot)) == 4
                )
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshotClient))
                    == 12
                )
                assert (await rfm.active_snapshot(db)).client_count == 3

    asyncio.run(run())


def test_failed_calculation_does_not_clean_legacy_history(monkeypatch):
    async def run():
        async with database() as (engine, sessions):
            await seed(sessions)

            async def postpone(*a):
                return {"status": "busy"}

            monkeypatch.setattr(rfm, "cleanup_snapshots", postpone)
            for _ in range(6):
                built = await rfm.rebuild_snapshot(engine, as_of=END)
            calls = []

            async def cleanup(*a):
                calls.append(True)

            async def fail(*a, **kw):
                raise RuntimeError("calculation failed")

            monkeypatch.setattr(rfm, "cleanup_snapshots", cleanup)
            monkeypatch.setattr(rfm, "rfm_rows", fail)
            with pytest.raises(RuntimeError, match="calculation failed"):
                await rfm.rebuild_snapshot(engine, as_of=END)
            assert not calls
            async with sessions() as db:
                assert (await rfm.active_snapshot(db)).id == built["id"]
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshot)) == 6
                )

    asyncio.run(run())


def test_migration_additive_and_reversible(sales_pg):
    pg = sales_pg
    from alembic import command
    from alembic.config import Config
    from pathlib import Path
    from sqlalchemy import inspect

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).parents[1] / "alembic")
    )
    command.upgrade(config, "20261116_30")
    import start_backend as launcher
    from app.models import Base

    launcher.check_schema(pg[0], Base.metadata, "20261116_30")
    with pg[0].connect() as conn:
        assert "rfm_refresh_state" in inspect(conn).get_table_names()
        assert conn.scalar(text("SELECT count(*) FROM rfm_refresh_state")) == 0
        fks = inspect(conn).get_foreign_keys("rfm_snapshot_clients")
        assert any(fk["options"].get("ondelete") == "CASCADE" for fk in fks)
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).parents[1] / "alembic")
    )
    command.downgrade(config, "20261114_29")
    with pg[0].connect() as conn:
        assert "rfm_refresh_state" not in inspect(conn).get_table_names()
        assert "rfm_snapshots" in inspect(conn).get_table_names()
    launcher.migrate(pg[0], "20261116_30", Base.metadata)
    launcher.migrate(pg[0], "20261116_30", Base.metadata)
    from sqlalchemy import MetaData

    launcher.check_schema(pg[0], MetaData(), "20261116_30")
    with pg[0].begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE rfm_refresh_state DROP CONSTRAINT ck_rfm_refresh_singleton"
            )
        )
    with pytest.raises(launcher.StartupBlocked, match="singleton"):
        launcher.check_schema(pg[0], MetaData(), "20261116_30")


def test_builder_rechecks_activity_after_preflight(monkeypatch):
    async def run():
        async with database() as (engine, sessions):
            await seed(sessions)
            monkeypatch.setattr(rfm, "current_date", lambda: END)
            await rfm.rebuild_snapshot(engine, as_of=END)
            async with sessions() as db:
                await changed(db)
                await db.commit()
            assert (await rfm.refresh_tick(engine))["status"] == "pending"
            await expire_window(sessions)
            # After a scheduler's preflight, another import can make progress
            # without adding sales (e.g. duplicate rows). Builder must recheck.
            async with sessions() as db:
                batch = await db.get(ImportBatch, 1)
                batch.processed_rows += 1
                await db.commit()
            assert (await rfm.rebuild_snapshot(engine, background=True, as_of=END))[
                "status"
            ] == "pending"
            async with sessions() as db:
                assert (
                    await db.scalar(select(func.count()).select_from(RfmSnapshot)) == 1
                )
            await expire_window(sessions)
            assert (await rfm.refresh_tick(engine))["status"] == "current"

    asyncio.run(run())
