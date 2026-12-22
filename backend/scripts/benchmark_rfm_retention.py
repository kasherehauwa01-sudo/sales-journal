"""Synthetic local PostgreSQL only. One fresh database per run, never production.

Example: PYTHONPATH=backend python backend/scripts/benchmark_rfm_retention.py
 --url postgresql+asyncpg://rfmlab@127.0.0.1:55432/rfm_hardening_benchmark_50000
 --clients 50000 --container rfm-hardening-lab --output /tmp/result.json
Database must be empty. Keeps generated data for inspection; does not drop it.
"""

import argparse
import asyncio
from contextlib import suppress
import importlib.util
import json
from pathlib import Path
import resource
import statistics
import subprocess
import threading
import time

from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from app.config import settings
from app.models import RfmSnapshot, RfmSnapshotClient, RfmSnapshotState, RfmRefreshState
from app.services.rfm_retention import cleanup_batch


async def run(args):
    url = make_url(args.url)
    if (
        url.host not in {"localhost", "127.0.0.1"}
        or url.database != f"rfm_hardening_benchmark_{args.clients}"
    ):
        raise ValueError("Dedicated local synthetic database required")
    engine = create_async_engine(url, pool_size=1, max_overflow=0)
    settings.rfm_cleanup_batch_size = args.batch_size
    settings.rfm_cleanup_batch_delay_seconds = 0
    tables = [
        RfmSnapshot.__table__,
        RfmSnapshotClient.__table__,
        RfmSnapshotState.__table__,
        RfmRefreshState.__table__,
    ]
    async with engine.begin() as conn:
        if await conn.scalar(text("SELECT to_regclass('rfm_snapshots')")):
            raise ValueError("Fresh empty benchmark database required")
        for table in tables:
            await conn.run_sync(lambda c, t=table: t.create(c))
        path = (
            Path(__file__).parents[1]
            / "alembic/versions/20261217_31_rfm_retention_hardening.py"
        )
        spec = importlib.util.spec_from_file_location("hardening_migration", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for sql in mod.TRIGGER_SQL:
            await conn.execute(text(sql))
        for i in range(6):
            count = args.clients // 2 if i < 2 else 47500
            await conn.execute(
                text(
                    """INSERT INTO rfm_snapshots
                (id,period_from,period_to,calculated_at,client_count,duration_ms,algorithm_version,boundaries)
                VALUES (:id,'2025-01-01','2026-01-01',now()+:n*interval '1 second',:count,0,1,'{}')"""
                ),
                {"id": str(i), "n": i, "count": count},
            )
            await conn.execute(
                text(
                    """INSERT INTO rfm_snapshot_clients
                (snapshot_id,client_key,client,r_score,f_score,m_score,rfm_code,segment,tags,
                 recency_days,frequency,monetary,average_check,first_purchase,last_purchase,metrics)
                SELECT :id, lpad(g::text,12,'0'),'synthetic-'||g,3,3,3,'333','synthetic','[]',1,5,5000,1000,
                 '2025-01-01','2026-01-01',json_build_object('synthetic',
                 md5(g::text)||md5((g+1)::text)||md5((g+2)::text)||md5((g+3)::text)||
                 md5((g+4)::text)||md5((g+5)::text)||md5((g+6)::text)||md5((g+7)::text)||
                 md5((g+8)::text)||md5((g+9)::text)||md5((g+10)::text)||md5((g+11)::text)||
                 md5((g+12)::text)||md5((g+13)::text)||md5((g+14)::text)||md5((g+15)::text))
                FROM generate_series(1,:count) g"""
                ),
                {"id": str(i), "count": count},
            )
        await conn.execute(text("INSERT INTO rfm_snapshot_state VALUES (1,'5')"))
        await conn.execute(
            text("INSERT INTO rfm_refresh_state(id,cleanup_pending) VALUES (1,true)")
        )
        await conn.execute(text("ANALYZE rfm_snapshot_clients"))
    async with engine.connect() as conn:
        pid = await conn.scalar(text("SELECT pg_backend_pid()"))
        version = await conn.scalar(text("SELECT version()"))
        wal_start = await conn.scalar(text("SELECT pg_current_wal_insert_lsn()::text"))
        bytes_before = await conn.scalar(
            text("SELECT pg_total_relation_size('rfm_snapshot_clients')")
        )
    stop = threading.Event()
    rss = []
    pids = {pid}

    def monitor():
        while not stop.is_set():
            for backend_pid in tuple(pids):
                try:
                    raw = subprocess.check_output(
                        [
                            "docker",
                            "exec",
                            args.container,
                            "cat",
                            f"/proc/{backend_pid}/status",
                        ],
                        stderr=subprocess.DEVNULL,
                        text=True,
                    )
                    rss.append(
                        int(
                            next(
                                line.split()[1]
                                for line in raw.splitlines()
                                if line.startswith("VmRSS:")
                            )
                        )
                        * 1024
                    )
                except (subprocess.CalledProcessError, StopIteration):
                    pass
            stop.wait(0.25)

    monitor_thread = threading.Thread(target=monitor, daemon=True)
    monitor_thread.start()
    started = time.monotonic()
    results = []
    cancelled = False
    try:
        while True:
            result = await cleanup_batch(engine)
            if result["status"] not in {"pending", "cleaned"}:
                raise RuntimeError(str(result))
            results.append(result)
            if len(results) == 3:
                async with engine.connect() as conn:
                    count_before = await conn.scalar(
                        text("SELECT count(*) FROM rfm_snapshot_clients")
                    )

                def cancel(conn, cursor, statement, params, context, many):
                    if statement.startswith("DELETE FROM rfm_snapshot_clients"):
                        asyncio.current_task().cancel()

                event.listen(engine.sync_engine, "after_cursor_execute", cancel)
                task = asyncio.create_task(cleanup_batch(engine))
                with suppress(asyncio.CancelledError):
                    await task
                cancelled = task.cancelled()
                event.remove(engine.sync_engine, "after_cursor_execute", cancel)
                await engine.dispose()
                engine = create_async_engine(url, pool_size=1, max_overflow=0)
                async with engine.connect() as conn:
                    pids.add(await conn.scalar(text("SELECT pg_backend_pid()")))
                    assert (
                        await conn.scalar(
                            text("SELECT count(*) FROM rfm_snapshot_clients")
                        )
                        == count_before
                    )
            if result["status"] == "cleaned":
                break
            await asyncio.sleep(args.delay)
        elapsed = time.monotonic() - started
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT count(*) FROM rfm_snapshots")) == 4
            assert (
                await conn.scalar(text("SELECT count(*) FROM rfm_snapshot_clients"))
                == 190000
            )
            assert (
                await conn.scalar(
                    text("SELECT active_snapshot_id FROM rfm_snapshot_state")
                )
                == "5"
            )
            wal = int(
                await conn.scalar(
                    text(
                        "SELECT pg_wal_lsn_diff(pg_current_wal_insert_lsn(),CAST(CAST(:start AS text) AS pg_lsn))"
                    ),
                    {"start": wal_start},
                )
            )
            bytes_after = await conn.scalar(
                text("SELECT pg_total_relation_size('rfm_snapshot_clients')")
            )
        locks = [r["lock_held_ms"] for r in results]
        output = {
            "clients_deleted": args.clients,
            "clients_retained": 190000,
            "batch_size": args.batch_size,
            "delay_seconds": args.delay,
            "elapsed_seconds": round(elapsed, 3),
            "wal_bytes": wal,
            "python_peak_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            * 1024,
            "postgres_backend_sampled_peak_rss_bytes": max(rss) if rss else None,
            "postgres_rss_samples": len(rss),
            "cleanup_commits": len(results),
            "cancelled_transactions": int(cancelled),
            "interrupted_batch_rolled_back_and_connections_restarted": cancelled,
            "lock_max_ms": max(locks),
            "lock_p95_ms": sorted(locks)[int(0.95 * (len(locks) - 1))],
            "lock_mean_ms": round(statistics.mean(locks), 3),
            "table_bytes_before": bytes_before,
            "table_bytes_after": bytes_after,
            "postgres_version": version,
            "memory_note": "Python lifetime peak; PG backend RSS sampled every .25s, includes shared buffers mapped by that backend. Not total server RAM. WAL is cluster-wide during cleanup, includes cancellation and autovacuum.",
        }
        Path(args.output).write_text(json.dumps(output, indent=2) + "\n")
        print(json.dumps(output), flush=True)
    finally:
        stop.set()
        monitor_thread.join(timeout=5)
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--container", required=True)
    parser.add_argument(
        "--clients", type=int, choices=[50000, 250000, 500000, 1000000], required=True
    )
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--output", required=True)
    asyncio.run(run(parser.parse_args()))
