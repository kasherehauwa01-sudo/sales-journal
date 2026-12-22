"""Concurrency regressions against the isolated PostgreSQL import-control fixture."""

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from alembic import command
from alembic.config import Config
from app.models import RfmRefreshState, RfmSnapshot, RfmSnapshotState
from app.services import rfm_retention as cleaner
from app.services import rfm_snapshot as rfm
from app.services.runtime_lock import RuntimeLockLost
from app.services.source_control import advisory
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool
from start_backend import SCHEMA_LOCK, revision
from test_import_control import pg as pg_fixture
from test_rfm_hardening import counts, populate
from test_rfm_hardening import hardening_pg as hardening_pg_fixture
from test_rfm_snapshot import END
from test_sales_control import sales_pg as sales_pg_fixture

pg, sales_pg, hardening_pg = pg_fixture, sales_pg_fixture, hardening_pg_fixture

BACKEND = Path(__file__).parents[1]
CYCLES = max(1, int(os.environ.get("RFM_SAFETY_STRESS_CYCLES", "1")))


def config():
    result = Config()
    result.set_main_option("script_location", str(BACKEND / "alembic"))
    return result


def observer_for(engine, schema):
    return create_async_engine(
        engine.url,
        poolclass=NullPool,
        connect_args={
            "server_settings": {
                "search_path": schema,
                "application_name": "rfm-safety-observer",
            }
        },
    )


async def available(conn, key):
    return await conn.scalar(
        text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key}
    )


async def assert_job_can_lock(observer):
    async with observer.begin() as conn:
        assert await available(conn, SCHEMA_LOCK)
        assert await available(conn, cleaner.RFM_LOCK)


async def active_id(sessions):
    async with sessions() as db:
        return await db.scalar(select(RfmSnapshotState.active_snapshot_id))


async def no_client_leaks(observer):
    async with observer.begin() as conn:
        assert (
            await conn.scalar(
                text(
                    """
            SELECT count(*) FROM pg_stat_activity
            WHERE datname=current_database() AND backend_type='client backend'
              AND pid<>pg_backend_pid()
        """
                )
            )
            == 0
        )


def test_runtime_loss_fences_new_sql_cancels_delete_and_allows_restart(
    request, monkeypatch
):
    from app import main

    _, engine, setup_sessions, schema = request.getfixturevalue("hardening_pg")
    monkeypatch.setattr(main, "engine", engine)

    async def run():
        observer = observer_for(engine, schema)
        sessions = async_sessionmaker(observer, expire_on_commit=False)
        real_delete = cleaner.delete_client_batch
        app_client = lambda: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        )
        try:
            await populate(engine, setup_sessions, count=4)

            async def cycle(index):
                expected_active = (await rfm.rebuild_snapshot(engine, as_of=END))["id"]
                assert (await cleaner.cleanup_batch(engine))[
                    "batch_deleted_clients"
                ] == 2
                saved = await counts(sessions)
                reached_delete, cancelled, release = (
                    asyncio.Event(),
                    asyncio.Event(),
                    asyncio.Event(),
                )

                async def pause_after_delete(*args):
                    removed = await real_delete(*args)
                    assert removed == 1
                    reached_delete.set()
                    try:
                        await asyncio.Event().wait()
                    except asyncio.CancelledError:
                        cancelled.set()
                        await release.wait()
                        raise

                async def worker():
                    await cleaner.cleanup_batch(engine)
                    pytest.fail("worker did not stop")

                with monkeypatch.context() as transient:
                    transient.setattr(
                        cleaner, "delete_client_batch", pause_after_delete
                    )
                    transient.setattr(main, "background_workers", worker)
                    async with main.lifespan(main.app):
                        try:
                            await asyncio.wait_for(reached_delete.wait(), 5)
                            lease = main.app.state.runtime_lock

                            async with observer.begin() as conn:
                                assert not await available(conn, SCHEMA_LOCK)
                                assert await conn.scalar(
                                    text("SELECT pg_terminate_backend(:pid, 5000)"),
                                    {"pid": lease.owner["pid"]},
                                )
                            # Regardless of which detector wins, existing SQL holds a
                            # shared transaction-level lock until the worker rolls back.
                            await asyncio.wait_for(cancelled.wait(), 5)
                            async with observer.begin() as conn:
                                assert not await available(conn, SCHEMA_LOCK)
                            with pytest.raises(RuntimeLockLost):
                                async with engine.begin() as conn:
                                    await conn.execute(text("SELECT 1"))
                            async with app_client() as client:
                                health = await client.get("/api/health/rfm")
                                assert health.status_code == 503
                                assert health.json()["runtime_lock"] == "lost"
                        finally:
                            release.set()
                    assert await counts(sessions) == saved
                    assert await active_id(sessions) == expected_active
                    await assert_job_can_lock(observer)
                    await no_client_leaks(observer)
                    if index == 0:
                        with pytest.raises(
                            RuntimeError, match="Finish pending RFM retirement"
                        ):
                            await asyncio.to_thread(
                                command.downgrade, config(), "20261116_30"
                            )
                        assert await counts(sessions) == saved

                # Restart rather than reacquire inside the failed lifespan.
                finished = asyncio.Event()

                async def after_restart():
                    await cleaner.cleanup_batch(engine)
                    finished.set()
                    await asyncio.Event().wait()

                monkeypatch.setattr(main, "background_workers", after_restart)
                async with main.lifespan(main.app):
                    await asyncio.wait_for(finished.wait(), 5)
                    assert not main.app.state.runtime_lock.lost.is_set()
                    assert await counts(sessions) == (4, 12)
                    assert await active_id(sessions) == expected_active
                await assert_job_can_lock(observer)
                await no_client_leaks(observer)

            for index in range(CYCLES):
                await cycle(index)
        finally:
            await observer.dispose()

    asyncio.run(run())


def test_new_transaction_cannot_race_a_slow_heartbeat(request, monkeypatch):
    from app import main
    from app.services.runtime_lock import RuntimeLock

    _, engine, _, schema = request.getfixturevalue("hardening_pg")
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(RuntimeLock, "poll_seconds", 30)

    async def run():
        observer = observer_for(engine, schema)
        launch_query, cancelled = asyncio.Event(), asyncio.Event()

        async def worker():
            try:
                await launch_query.wait()
                with pytest.raises(RuntimeLockLost):
                    async with engine.begin() as conn:
                        await conn.execute(text("SELECT 1 /* worker payload */"))
            finally:
                cancelled.set()

        monkeypatch.setattr(main, "background_workers", worker)
        try:
            async with main.lifespan(main.app):
                lease = main.app.state.runtime_lock
                async with observer.begin() as conn:
                    assert await conn.scalar(
                        text("SELECT pg_terminate_backend(:pid, 5000)"),
                        {"pid": lease.owner["pid"]},
                    )
                assert not lease.lost.is_set()
                launch_query.set()
                await asyncio.wait_for(cancelled.wait(), 5)
                assert lease.lost.is_set()
            await assert_job_can_lock(observer)
            await no_client_leaks(observer)
        finally:
            await observer.dispose()

    asyncio.run(run())


def test_direct_downgrade_refuses_cleaner_and_retiring_then_retries(
    request, monkeypatch
):
    sync, engine, sessions, schema = request.getfixturevalue("hardening_pg")
    migration = config()

    async def run():
        observer = observer_for(engine, schema)
        try:
            ids = await populate(engine, sessions, count=5)
            before = await counts(sessions)
            in_delete = asyncio.Event()
            delete = cleaner.delete_client_batch

            async def hold_after_delete(*args):
                assert await delete(*args) == 2
                in_delete.set()
                await asyncio.Event().wait()

            with monkeypatch.context() as transient:
                transient.setattr(cleaner, "delete_client_batch", hold_after_delete)
                batch = asyncio.create_task(cleaner.cleanup_batch(engine))
                try:
                    await asyncio.wait_for(in_delete.wait(), 5)
                    await asyncio.to_thread(command.current, migration)
                    child = await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-m",
                        "alembic",
                        "downgrade",
                        "20261116_30",
                        cwd=BACKEND,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    try:
                        _, stderr = await asyncio.wait_for(child.communicate(), 15)
                        assert child.returncode != 0 and b"RFM work is active" in stderr
                    finally:
                        if child.returncode is None:
                            child.kill()
                            await child.wait()
                finally:
                    batch.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await batch
            assert await counts(sessions) == before

            result = await cleaner.cleanup_batch(engine)
            assert result["batch_deleted_clients"] == 2
            saved = await counts(sessions)
            for _ in range(CYCLES):
                with pytest.raises(RuntimeError, match="Finish pending RFM retirement"):
                    await asyncio.to_thread(command.downgrade, migration, "20261116_30")
                async with sessions() as db:
                    assert (await db.get(RfmSnapshot, ids[0])).retiring_at is not None
                    assert (await db.get(RfmRefreshState, 1)).cleanup_pending
                    assert await active_id(sessions) == ids[-1]
                assert await counts(sessions) == saved
                await assert_job_can_lock(observer)
                await no_client_leaks(observer)

            assert (await cleaner.cleanup_batch(engine))["batch_deleted_clients"] == 1
            await asyncio.to_thread(command.downgrade, migration, "20261116_30")
            with sync.connect() as conn:
                assert revision(conn) == "20261116_30"
        finally:
            await observer.dispose()

    asyncio.run(run())


def test_direct_downgrade_connection_loss_keeps_schema_and_marker(request):
    sync, engine, sessions, _ = request.getfixturevalue("hardening_pg")

    async def seed():
        await populate(engine, sessions, count=5)
        await cleaner.cleanup_batch(engine)
        return await counts(sessions)

    saved = asyncio.run(seed())
    terminated = []

    def terminate_after_check(conn, cursor, statement, params, context, many):
        if (
            "SELECT EXISTS(SELECT 1 FROM rfm_snapshots WHERE retiring_at IS NOT NULL)"
            not in statement
        ):
            return
        pid = conn.connection.driver_connection.info.backend_pid
        with sync.begin() as observer:
            assert observer.scalar(
                text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}
            )
        terminated.append(pid)
        # Reproduce a network/session loss inside the guard, before DDL.
        cursor.execute("SELECT 1")

    event.listen(Engine, "after_cursor_execute", terminate_after_check)
    try:
        with pytest.raises(DBAPIError):
            command.downgrade(config(), "20261116_30")
    finally:
        event.remove(Engine, "after_cursor_execute", terminate_after_check)
    assert len(terminated) == 1
    with sync.begin() as conn:
        assert revision(conn) == "20261217_31"
        assert (
            conn.scalar(
                text("SELECT count(*) FROM rfm_snapshots WHERE retiring_at IS NOT NULL")
            )
            == 1
        )
        for key in (SCHEMA_LOCK, cleaner.RFM_LOCK):
            assert conn.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": key})
    assert asyncio.run(counts(sessions)) == saved


@pytest.mark.parametrize("phase", ["waiting", "acquired", "body", "release"])
def test_advisory_cancellation_releases_or_discards_pooled_session(request, phase):
    _, engine, _, schema = request.getfixturevalue("pg")
    observer = observer_for(engine, schema)
    pooled = create_async_engine(
        engine.url,
        pool_size=1,
        max_overflow=0,
        connect_args={"server_settings": {"search_path": schema}},
    )
    key = 734190229

    async def run():
        try:

            async def cycle():
                reached, proceed = asyncio.Event(), asyncio.Event()
                pid_before = []
                real_commit, real_scalar = (
                    AsyncConnection.commit,
                    AsyncConnection.scalar,
                )

                async def commit(conn):
                    await real_commit(conn)
                    if phase == "acquired" and conn.engine is pooled:
                        reached.set()
                        await proceed.wait()

                async def scalar(conn, statement, *args, **kwargs):
                    if (
                        conn.engine is pooled
                        and "pg_advisory_unlock" in str(statement)
                        and phase == "release"
                    ):
                        reached.set()
                        await proceed.wait()
                    value = await real_scalar(conn, statement, *args, **kwargs)
                    if (
                        phase == "waiting"
                        and conn.engine is pooled
                        and "pg_try_advisory_lock" in str(statement)
                        and value is False
                    ):
                        reached.set()
                        await proceed.wait()
                    if conn.engine is pooled and "pg_backend_pid" in str(statement):
                        pid_before.append(value)
                    return value

                async def actor():
                    async with advisory(pooled, key=key, wait=True) as conn:
                        await conn.scalar(text("SELECT pg_backend_pid()"))
                        if phase == "body":
                            reached.set()
                            await proceed.wait()

                with patch.object(AsyncConnection, "commit", commit), patch.object(
                    AsyncConnection, "scalar", scalar
                ):
                    async with observer.begin() as gate:
                        if phase == "waiting":
                            assert await available(gate, key)
                        task = asyncio.create_task(actor())
                        try:
                            await asyncio.wait_for(reached.wait(), 5)
                        finally:
                            task.cancel()
                            await asyncio.sleep(0)
                            task.cancel()
                            proceed.set()
                            with pytest.raises(asyncio.CancelledError):
                                await asyncio.wait_for(task, 5)
                # Closing a cancelled asyncpg wait is asynchronous on the
                # server. Poll an independent connection, without letting a
                # pooled session hide an unreleased lock.
                async with asyncio.timeout(5):
                    async with observer.begin() as conn:
                        while not await available(conn, key):
                            await asyncio.sleep(0.01)
                async with advisory(pooled, key=key) as conn:
                    pid = await conn.scalar(text("SELECT pg_backend_pid()"))
                    if phase in {"body", "release"}:
                        assert pid_before == [pid]
                assert pooled.pool.checkedout() == 0
                await pooled.dispose()
                await no_client_leaks(observer)

            for _ in range(CYCLES):
                await cycle()
        finally:
            await pooled.dispose()
            await observer.dispose()

    asyncio.run(run())
