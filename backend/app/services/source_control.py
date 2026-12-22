"""Shared sales/catalog ownership. Stable IDs also protect reviewed updaters."""

import asyncio
import logging
from contextlib import asynccontextmanager

from sqlalchemy import text

log = logging.getLogger(__name__)

SOURCE_LOCK = 734190220
WORKER_LOCK = 734190221
CATALOG_LOCK = 734190117


class ResourceBusy(RuntimeError):
    pass


async def finish_cleanup(operation):
    """Finish disposal even on repeated cancellation, then propagate it."""
    task = asyncio.create_task(operation)
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        if not task.cancelled():
            task.exception()
        raise asyncio.CancelledError
    return task.result()


@asynccontextmanager
async def advisory(engine, *, key=SOURCE_LOCK, shared=False, wait=False):
    if engine.dialect.name != "postgresql":
        yield None  # Isolated SQLite tests only.
        return
    connection = await engine.connect()
    uncertain = False
    owned = False

    async def close():
        try:
            if uncertain:
                await connection.invalidate()
            elif owned:
                if connection.invalidated:
                    return  # The physical session is already gone.
                # A failed body can leave an aborted transaction.
                await connection.rollback()
                unlock = "pg_advisory_unlock" + ("_shared" if shared else "")
                unlocked = await connection.scalar(
                    text(f"SELECT {unlock}(:key)"), {"key": key}
                )
                if not unlocked:
                    log.warning("Advisory lock already absent at release (key=%s)", key)
                    await connection.invalidate()
                else:
                    await connection.commit()
        except BaseException:
            log.exception("Advisory lock cleanup failed (key=%s)", key)
            await connection.invalidate()
            raise
        finally:
            try:
                await connection.close()
            except BaseException:
                log.exception("Advisory connection close failed (key=%s)", key)
                await connection.invalidate()
                raise

    failed = False
    try:
        # Never leave a server-side blocking advisory waiter behind. Closing an
        # asyncpg session can race cancellation of pg_advisory_lock: PostgreSQL
        # may not observe the closed socket until the waiting query completes.
        function = "pg_try_advisory_lock" + ("_shared" if shared else "")
        while True:
            # Cancellation can obscure whether the lock was granted.
            uncertain = True
            if await connection.scalar(text(f"SELECT {function}(:key)"), {"key": key}):
                await connection.commit()
                owned = True
                uncertain = False
                break
            uncertain = False
            if not wait:
                raise ResourceBusy("resource_busy")
            await connection.rollback()
            await asyncio.sleep(0.1)
        yield connection
    except BaseException:
        failed = True
        raise
    finally:
        try:
            await finish_cleanup(close())
        except Exception:
            if not failed:
                raise


async def verify(connection, key):
    if connection is None:
        return
    owned = await connection.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid() AND classid=0 AND objid=:key AND objsubid=1 AND granted)"
        ),
        {"key": key},
    )
    if not owned:
        raise ResourceBusy("lost_lock")
    await connection.commit()
