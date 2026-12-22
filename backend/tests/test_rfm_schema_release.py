"""Release checks against disposable PostgreSQL; never contact a server."""

import importlib.util
import io
import json
import os
import socket
import sys
import time
import urllib.request
from pathlib import Path
import subprocess
import tarfile

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import event, text
from test_import_control import pg
from test_sales_control import sales_pg
import start_backend as launcher

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "rfm_release", ROOT / "tools/rfm_schema_release.py"
)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def test_manifest_pins_release_and_rejects_bad_checksum(tmp_path):
    manifest = release.prepare_manifest()
    raw = json.dumps(manifest).encode()
    path = tmp_path / "manifest.json"
    path.write_bytes(raw)
    assert release.verify_manifest(path, release.digest(raw)) == manifest
    with pytest.raises(ValueError, match="checksum"):
        release.verify_manifest(path, "0" * 64)
    manifest["files"]["backend/start_backend.py"] = "0" * 64
    raw = json.dumps(manifest).encode()
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="file checksum"):
        release.verify_manifest(path, release.digest(raw))


@pytest.mark.parametrize("running", [True, False])
def test_stopped_runtime_inventory(monkeypatch, running):
    def output(args, **kwargs):
        if args[1] == "ps":
            return "test-id\n"
        return json.dumps([{"Id": "test-id", "State": {"Running": running}}])

    monkeypatch.setattr(release.subprocess, "check_output", output)
    if running:
        with pytest.raises(RuntimeError, match="must be stopped"):
            release.stopped_backend_ids("lab", "backend")
    else:
        assert release.stopped_backend_ids("lab", "backend") == ["test-id"]


def test_release_upgrade_interruption_resume_and_reviewed_rollback(
    sales_pg, monkeypatch, tmp_path
):
    engine = sales_pg[0]
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "backend/alembic"))
    command.upgrade(cfg, release.R29)
    manifest = release.prepare_manifest()
    archive = subprocess.check_output(
        ["git", "archive", release.PREVIOUS, "backend"], cwd=ROOT
    )
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(tmp_path, filter="data")
    previous = tmp_path / "backend"
    release.verify_previous(previous, manifest)
    original = launcher.migrate_locked

    def interrupted(conn, direction, target, root):
        if target == release.R31:
            raise RuntimeError("simulated interruption")
        original(conn, direction, target, root)

    monkeypatch.setattr(launcher, "migrate_locked", interrupted)
    with pytest.raises(RuntimeError, match="simulated"):
        release.apply_release(
            engine, "upgrade", manifest, runtime_check=lambda: ["stopped"]
        )
    with engine.connect() as conn:
        assert launcher.revision(conn) == release.R30
    monkeypatch.setattr(launcher, "migrate_locked", original)
    assert (
        release.apply_release(
            engine, "upgrade", manifest, runtime_check=lambda: ["stopped"]
        )["schema"]
        == release.R31
    )
    assert (
        release.apply_release(
            engine, "upgrade", manifest, runtime_check=lambda: ["stopped"]
        )["schema"]
        == release.R31
    )
    # The unmodified old launcher must reject schema31, not run old code on it.
    old_check = [
        sys.executable,
        "-B",
        str(previous / "start_backend.py"),
        "--check-only",
        "--expected-revision",
        release.R29,
    ]
    old_env = {**os.environ, "PYTHONPATH": str(previous)}
    rejected = subprocess.run(
        old_check, cwd=previous, env=old_env, text=True, capture_output=True, timeout=15
    )
    assert rejected.returncode != 0 and "Unsupported" in rejected.stderr
    result = release.apply_release(
        engine,
        "rollback",
        manifest,
        runtime_check=lambda: ["stopped"],
        previous_backend=previous,
    )
    assert result["schema"] == release.R29 and not result["backend_started"]
    with release.release_guard(engine):
        blocked = subprocess.run(
            old_check,
            cwd=previous,
            env=old_env,
            text=True,
            capture_output=True,
            timeout=15,
        )
        assert (
            blocked.returncode != 0
            and "STARTUP_BLOCKED: OperationalError" in blocked.stderr
        )

    # Start the frozen previous application only AFTER the explicit downgrade.
    env = {
        **os.environ,
        "PYTHONPATH": str(previous),
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
        "ANALYTICS_SIGNALS_ENABLED": "false",
        "ANALYTICS_AUTOMATION_ENABLED": "false",
    }
    # The reviewed launcher has passed preflight. Use an ephemeral port for the
    # old ASGI application so independent test suites cannot collide on 8000.
    subprocess.run(
        old_check, cwd=previous, env=old_env, check=True, capture_output=True
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with (tmp_path / "old-runtime.log").open("w") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--lifespan",
                "off",
            ],
            cwd=previous,
            env=env,
            stdout=log,
            stderr=log,
        )
        try:
            healthy = False
            for _ in range(150):
                if process.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/api/health", timeout=0.2
                    ) as response:
                        healthy = response.status == 200
                    if healthy:
                        break
                except OSError:
                    time.sleep(0.1)
            assert healthy, (tmp_path / "old-runtime.log").read_text()
            args = Path(f"/proc/{process.pid}/cmdline").read_bytes().split(b"\0")
            assert b"app.main:app" in args and b"--lifespan" in args
        finally:
            process.terminate()
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    # The frozen old launcher above actually ran --check-only after downgrade.
    (previous / "start_backend.py").write_text("# tampered")
    with pytest.raises(ValueError, match="checksum"):
        release.apply_release(
            engine,
            "rollback",
            manifest,
            runtime_check=lambda: ["stopped"],
            previous_backend=previous,
        )


def test_release_rejects_live_client_and_shared_runtime_lock(sales_pg):
    engine = sales_pg[0]
    with engine.connect() as live:
        live.execute(text("SELECT 1"))
        live.commit()
        with pytest.raises(RuntimeError, match="Other database clients"):
            with release.release_guard(engine):
                pass
        live.execute(
            text("SELECT pg_advisory_lock_shared(:key)"),
            {"key": launcher.SCHEMA_LOCK},
        )
        live.commit()
        try:
            with pytest.raises(RuntimeError, match="lock busy"):
                with release.release_guard(engine):
                    pass
        finally:
            live.execute(
                text("SELECT pg_advisory_unlock_shared(:key)"),
                {"key": launcher.SCHEMA_LOCK},
            )
            live.commit()


def test_release_rejects_unknown_revision(sales_pg):
    with sales_pg[0].begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num='unknown'"))
    with pytest.raises(launcher.StartupBlocked, match="Unsupported"):
        release.apply_release(
            sales_pg[0], "upgrade", {}, runtime_check=lambda: ["stopped"]
        )


def test_invalid_manifest_is_rejected_before_importing_bundle_code(tmp_path):
    root = tmp_path / "untrusted"
    (root / "tools").mkdir(parents=True)
    (root / "backend").mkdir()
    (root / "tools/rfm_schema_release.py").write_bytes(
        (ROOT / "tools/rfm_schema_release.py").read_bytes()
    )
    (root / "backend/start_backend.py").write_text(
        "raise RuntimeError('UNVERIFIED_CODE_EXECUTED')"
    )
    manifest = root / "manifest.json"
    manifest.write_text("{}")
    result = subprocess.run(
        [
            sys.executable,
            str(root / "tools/rfm_schema_release.py"),
            "apply",
            "--manifest",
            str(manifest),
            "--manifest-sha256",
            "0" * 64,
            "--action",
            "upgrade",
            "--project",
            "local-test",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0 and "Unreviewed manifest checksum" in result.stderr
    assert "UNVERIFIED_CODE_EXECUTED" not in result.stderr


def test_release_migrates_on_guarded_connection_not_subprocess_settings(
    request, monkeypatch
):
    engine, *_ = request.getfixturevalue("sales_pg")
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "backend/alembic"))
    command.upgrade(cfg, release.R29)

    # A child with a separate effective configuration must not run a migration.
    # This database does not exist and is on the isolated localhost test server.
    monkeypatch.setenv(
        "DATABASE_URL",
        engine.url.set(database="rfm_audit_missing_database").render_as_string(
            hide_password=False
        ),
    )
    guarded_pids = set()
    ddl_pids = set()
    ddl_seen = []

    def observe_sql(conn, cursor, statement, params, context, many):
        driver = conn.connection.driver_connection
        if statement.startswith("SELECT pg_try_advisory_lock("):
            guarded_pids.add(driver.info.backend_pid)
        if statement.lstrip().startswith(
            ("CREATE TABLE rfm_refresh_state", "ALTER TABLE rfm_snapshots")
        ):
            ddl_seen.append(statement)
            ddl_pids.add(driver.info.backend_pid)
            with driver.cursor() as probe:
                probe.execute(
                    """
                    SELECT EXISTS (
                      SELECT 1 FROM pg_locks
                      WHERE pid=pg_backend_pid() AND locktype='advisory'
                        AND classid=0 AND objid=%s AND objsubid=1
                        AND mode='ExclusiveLock' AND granted
                    )
                """,
                    (launcher.SCHEMA_LOCK,),
                )
                assert probe.fetchone() == (True,)

    def unexpected_child(*args, **kwargs):
        pytest.fail("Release upgrade spawned subprocess DDL")

    monkeypatch.setattr(release.subprocess, "run", unexpected_child)
    event.listen(engine, "before_cursor_execute", observe_sql)
    try:
        assert (
            release.apply_release(
                engine, "upgrade", {}, runtime_check=lambda: ["stopped"]
            )["schema"]
            == release.R31
        )
    finally:
        event.remove(engine, "before_cursor_execute", observe_sql)

    assert len(guarded_pids) == 1 and ddl_pids == guarded_pids
    assert any("CREATE TABLE rfm_refresh_state" in stmt for stmt in ddl_seen)
    assert any("ALTER TABLE rfm_snapshots" in stmt for stmt in ddl_seen)
    with engine.connect() as conn:
        assert launcher.revision(conn) == release.R31
