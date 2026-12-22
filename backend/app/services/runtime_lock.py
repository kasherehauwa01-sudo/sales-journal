"""Fence PostgreSQL work to the checked runtime session and schema."""

import asyncio
import logging

from sqlalchemy import event, text

log = logging.getLogger(__name__)

IDENTITY = text(
    "SELECT pg_backend_pid(), backend_start FROM pg_stat_activity WHERE pid=pg_backend_pid()"
)
OWNER = """
    SELECT EXISTS (
        SELECT 1 FROM pg_locks l JOIN pg_stat_activity a USING (pid)
        WHERE l.locktype='advisory'
          AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
          AND l.classid=0 AND l.objid=:key AND l.objsubid=1
          AND l.mode='ShareLock' AND l.granted
          AND l.pid=:pid AND a.backend_start=:started
    )
"""
FENCE = text(
    f"""
    SELECT CASE WHEN pg_try_advisory_xact_lock_shared(:key)
                THEN ({OWNER}) ELSE false END
"""
)


class RuntimeLockLost(RuntimeError):
    """This process cannot resume work without a new lifespan."""


class RuntimeLock:
    poll_seconds = 0.25
    probe_timeout_seconds = 1

    def __init__(self, engine, connection, key):
        self.engine = engine
        self.connection = connection
        self.key = key
        self.lost = asyncio.Event()
        self.owner = {}

    async def identify(self):
        pid, started = (await self.connection.execute(IDENTITY)).one()
        self.owner = {"key": self.key, "pid": pid, "started": started}
        if not await self.connection.scalar(text(OWNER), self.owner):
            raise RuntimeLockLost("runtime ownership missing at startup")
        await self.connection.commit()

    def mark_lost(self, reason):
        if not self.lost.is_set():
            self.lost.set()
            log.error(
                "PostgreSQL runtime lock lost (pid=%s, reason=%s); restart required",
                self.owner.get("pid"),
                reason,
            )

    def fence(self, conn):
        if conn is self.connection.sync_connection:
            return

        if self.lost.is_set():
            raise RuntimeLockLost("runtime lock lost")
        # A transaction that already passed this gate keeps a shared xact
        # lock through commit/rollback. DDL cannot start while it drains.
        try:
            if conn.scalar(FENCE, self.owner):
                return
            self.mark_lost("transaction_fence")
        except Exception as error:  # noqa: BLE001
            self.mark_lost(type(error).__name__)
        # A failing 'begin' callback has no SQLAlchemy transaction object yet.
        # Discard the driver session rather than pool a possibly locked one.
        conn.invalidate()
        raise RuntimeLockLost("runtime lock lost")

    async def monitor(self, worker):
        while not self.lost.is_set():
            try:
                await asyncio.wait_for(self.lost.wait(), self.poll_seconds)
            except TimeoutError:
                try:
                    async with asyncio.timeout(self.probe_timeout_seconds):
                        if (
                            self.connection.invalidated
                            or not await self.connection.scalar(text(OWNER), self.owner)
                        ):
                            self.mark_lost("heartbeat")
                        else:
                            await self.connection.commit()
                except Exception as error:  # noqa: BLE001
                    self.mark_lost(type(error).__name__)
        worker.cancel()

    def install(self):
        event.listen(self.engine.sync_engine, "begin", self.fence)

    def remove(self):
        event.remove(self.engine.sync_engine, "begin", self.fence)
