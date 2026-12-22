#!/usr/bin/env python3
"""Explicit stopped-runtime schema29->30->31 / 31->30->29 job. Never deploys.

The manifest digest must come from the reviewed release, NOT from an untrusted
bundle at execution time. Historical updater checksums remain untouched.
"""
import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import sqlalchemy as sa

R29, R30, R31 = "20261114_29", "20261116_30", "20261217_31"
PUBLISHED = {
    "backend/alembic/versions/20261114_29_category_season_snapshots.py": "c6b388b04a574123ea1a669485d429d2afc51125ab301c3df284f3b260af00e4",
    "backend/alembic/versions/20261116_30_rfm_refresh_state.py": "2e68e42c25fd688333537a33385d6da531eaee43f5d2811afd5726e276081b93",
}
# Frozen previous schema29 code. Actual production image identity must also be
# inventoried by the operator; matching only the database schema is insufficient.
PREVIOUS = "7feafc3"
LOCKS = [
    734190249,  # SCHEMA_LOCK; do not import unverified launcher code.
    734190222,
    734190221,
    734190220,
    734190117,
    734190271,
    734190272,
    734190270,
]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source_paths(root=ROOT):
    paths = [
        root / "backend/start_backend.py",
        root / "backend/requirements.txt",
        root / "backend/alembic.ini",
        root / "tools/rfm_schema_release.py",
    ]
    for directory in ("backend/app", "backend/alembic", "backend/scripts"):
        paths.extend((root / directory).rglob("*.py"))
    return sorted(p.relative_to(root).as_posix() for p in paths)


def prepare_manifest(root=ROOT):
    files = {name: digest((root / name).read_bytes()) for name in source_paths(root)}
    if any(files.get(name) != expected for name, expected in PUBLISHED.items()):
        raise ValueError("Published migration29/30 changed")
    archive = subprocess.check_output(["git", "archive", PREVIOUS, "backend"], cwd=root)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        previous = {
            m.name.removeprefix("backend/"): digest(tar.extractfile(m).read())
            for m in tar.getmembers()
            if m.isfile()
            and (m.name.endswith(".py") or m.name == "backend/requirements.txt")
        }
    return {
        "format": 1,
        "source": R29,
        "bridge": R30,
        "target": R31,
        "previous_commit": subprocess.check_output(
            ["git", "rev-parse", PREVIOUS], cwd=root, text=True
        ).strip(),
        "files": files,
        "previous_files": previous,
    }


def verify_manifest(path, expected_sha, root=ROOT):
    raw = Path(path).read_bytes()
    if len(expected_sha) != 64 or digest(raw) != expected_sha:
        raise ValueError("Unreviewed manifest checksum")
    manifest = json.loads(raw)
    if (
        manifest.get("format"),
        manifest.get("source"),
        manifest.get("bridge"),
        manifest.get("target"),
    ) != (1, R29, R30, R31):
        raise ValueError("Unreviewed schema transition")
    if set(manifest["files"]) != set(source_paths(root)):
        raise ValueError("Release file inventory differs")
    for name, expected in manifest["files"].items():
        path = root / name
        if path.is_symlink() or digest(path.read_bytes()) != expected:
            raise ValueError("Release file checksum differs: " + name)
    if any(
        manifest["files"].get(name) != expected for name, expected in PUBLISHED.items()
    ):
        raise ValueError("Published migration checksum differs")
    return manifest


def verify_previous(path, manifest):
    root = Path(path).resolve()
    for name, expected in manifest["previous_files"].items():
        candidate = root / name
        if (
            candidate.is_symlink()
            or not candidate.is_file()
            or digest(candidate.read_bytes()) != expected
        ):
            raise ValueError("Previous schema29 package checksum differs: " + name)


def stopped_backend_ids(project, service):
    if not project or not service:
        raise ValueError("Explicit Compose project and backend service required")
    ids = subprocess.check_output(
        [
            "docker",
            "ps",
            "-aq",
            "--filter",
            "label=com.docker.compose.project=" + project,
            "--filter",
            "label=com.docker.compose.service=" + service,
        ],
        text=True,
    ).split()
    if not ids:
        raise RuntimeError("No backend inventory: cannot prove stopped state")
    containers = json.loads(
        subprocess.check_output(["docker", "inspect", *ids], text=True)
    )
    if any(
        c["State"]["Running"]
        or c["State"].get("Restarting")
        or c["State"].get("Paused")
        for c in containers
    ):
        raise RuntimeError("Backend instances must be stopped before schema job")
    return sorted(c["Id"] for c in containers)


def require_no_clients(conn):
    # Fail closed even for read-only monitoring sessions: the operator must
    # establish an exclusive maintenance window, not guess which client is safe.
    count = conn.scalar(
        sa.text(
            """SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
        AND (backend_type='client backend' OR backend_type IS NULL) AND pid<>pg_backend_pid()"""
        )
    )
    conn.commit()
    if count:
        raise RuntimeError(
            "Other database clients are connected; stop all runtimes/jobs"
        )


@contextmanager
def release_guard(engine):
    with engine.connect() as conn:
        acquired = []
        try:
            for key in LOCKS:
                if not conn.scalar(
                    sa.text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
                ):
                    raise RuntimeError("Runtime/source/schema lock busy")
                acquired.append(key)
            conn.commit()
            require_no_clients(conn)
            yield conn
        finally:
            conn.rollback()
            for key in reversed(acquired):
                conn.execute(sa.text("SELECT pg_advisory_unlock(:key)"), {"key": key})
            conn.commit()


def migration_child(direction, target, root=ROOT):
    env = {
        **os.environ,
        "PGOPTIONS": os.environ.get("PGOPTIONS", "")
        + " -c lock_timeout=2000 -c statement_timeout=30000",
    }
    subprocess.run(
        [sys.executable, "-m", "alembic", direction, target],
        cwd=root / "backend",
        env=env,
        check=True,
    )


def apply_release(
    engine, action, manifest, *, runtime_check, previous_backend=None, root=ROOT
):
    # CLI reaches this trusted execution helper only after verify_manifest.
    import start_backend as launcher
    from app.models import Base

    if action not in {"upgrade", "rollback"}:
        raise ValueError("Explicit action required")
    if action == "rollback":
        if previous_backend is None:
            raise ValueError("Reviewed previous backend package required for rollback")
        verify_previous(previous_backend, manifest)
    inventory = runtime_check()
    with release_guard(engine) as conn:
        current = launcher.revision(conn)
        conn.commit()
        if current not in {R29, R30, R31}:
            raise RuntimeError("Unsupported source revision")
        launcher._check_schema(conn, Base.metadata, current)
        plan = (
            ([R30, R31] if current == R29 else [R31] if current == R30 else [])
            if action == "upgrade"
            else ([R30, R29] if current == R31 else [R29] if current == R30 else [])
        )
        for target in plan:
            if runtime_check() != inventory:
                raise RuntimeError("Backend inventory changed")
            require_no_clients(conn)
            # Never auto-downgrade on failure. An interrupted migration is resumed
            # from the actual committed version on the next explicit invocation.
            migration_child(
                "upgrade" if action == "upgrade" else "downgrade", target, root
            )
            launcher._check_schema(conn, Base.metadata, target)
            print(json.dumps({"schema_verified": target, "action": action}), flush=True)
        if runtime_check() != inventory:
            raise RuntimeError("Backend inventory changed")
        require_no_clients(conn)
    if action == "rollback":
        env = {
            **os.environ,
            "PYTHONPATH": str(Path(previous_backend).resolve()),
            "ANALYTICS_SIGNALS_ENABLED": "false",
            "ANALYTICS_AUTOMATION_ENABLED": "false",
        }
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(Path(previous_backend).resolve() / "start_backend.py"),
                "--check-only",
                "--expected-revision",
                R29,
            ],
            env=env,
            cwd=previous_backend,
            check=True,
        )
    # No docker start/up, no image deletion, and no application deployment here.
    return {
        "status": "verified",
        "schema": R31 if action == "upgrade" else R29,
        "backend_started": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare")
    prepare.add_argument("--output", required=True)
    run = sub.add_parser("apply")
    run.add_argument("--manifest", required=True)
    run.add_argument("--manifest-sha256", required=True)
    run.add_argument("--action", choices=["upgrade", "rollback"], required=True)
    run.add_argument("--project", required=True)
    run.add_argument("--backend-service", default="backend")
    run.add_argument("--previous-backend")
    args = parser.parse_args()
    if args.command == "prepare":
        raw = (json.dumps(prepare_manifest(), indent=2, sort_keys=True) + "\n").encode()
        with open(args.output, "xb") as out:
            out.write(raw)
        print(digest(raw))
        return
    manifest = verify_manifest(args.manifest, args.manifest_sha256)
    from app.config import settings
    import start_backend as launcher

    launcher.disabled(settings)
    engine = launcher.sync_engine(settings)
    try:
        result = apply_release(
            engine,
            args.action,
            manifest,
            runtime_check=lambda: stopped_backend_ids(
                args.project, args.backend_service
            ),
            previous_backend=args.previous_backend,
        )
        print(json.dumps(result))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
