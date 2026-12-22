"""Bounded retirement, durable cleanup monitoring. No source changes/backfill."""

from alembic import op
import sqlalchemy as sa

revision = "20261217_31"
down_revision = "20261116_30"
branch_labels = depends_on = None

TRIGGER_SQL = [
    """CREATE FUNCTION rfm_guard_active_snapshot() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF EXISTS (SELECT 1 FROM rfm_snapshots WHERE id=NEW.active_snapshot_id AND retiring_at IS NOT NULL) THEN
            RAISE EXCEPTION 'rfm_retiring_snapshot_cannot_be_active' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END $$""",
    """CREATE TRIGGER rfm_guard_active_snapshot BEFORE INSERT OR UPDATE OF active_snapshot_id
    ON rfm_snapshot_state FOR EACH ROW EXECUTE FUNCTION rfm_guard_active_snapshot()""",
    """CREATE FUNCTION rfm_guard_retirement() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE active_id varchar(36);
    BEGIN
        IF OLD.retiring_at IS NOT NULL AND NEW.retiring_at IS DISTINCT FROM OLD.retiring_at THEN
            RAISE EXCEPTION 'rfm_retirement_is_irreversible' USING ERRCODE='23514';
        END IF;
        IF NEW.retiring_at IS NOT NULL THEN
            SELECT active_snapshot_id INTO active_id FROM rfm_snapshot_state WHERE id=1 FOR UPDATE;
            IF active_id=NEW.id THEN
                RAISE EXCEPTION 'rfm_active_snapshot_cannot_retire' USING ERRCODE='23514';
            END IF;
        END IF;
        RETURN NEW;
    END $$""",
    """CREATE TRIGGER rfm_guard_retirement BEFORE UPDATE OF retiring_at ON rfm_snapshots
    FOR EACH ROW EXECUTE FUNCTION rfm_guard_retirement()""",
]


def upgrade():
    op.add_column(
        "rfm_snapshots",
        sa.Column("retiring_at", sa.DateTime(timezone=True), nullable=True),
    )
    for name in (
        "cleanup_last_attempt_at",
        "cleanup_next_attempt_at",
        "cleanup_last_success_at",
    ):
        op.add_column(
            "rfm_refresh_state",
            sa.Column(name, sa.DateTime(timezone=True), nullable=True),
        )
    op.add_column(
        "rfm_refresh_state",
        sa.Column("cleanup_last_error", sa.String(64), nullable=True),
    )
    for name in (
        "cleanup_failures",
        "cleanup_batches",
        "cleanup_deleted_clients",
        "cleanup_deleted_snapshots",
    ):
        kind = sa.Integer() if name == "cleanup_failures" else sa.BigInteger()
        op.add_column(
            "rfm_refresh_state",
            sa.Column(name, kind, nullable=False, server_default="0"),
        )
    for statement in TRIGGER_SQL:
        op.execute(statement)


def downgrade():
    # Never make a partially deleted generation appear complete to old code.
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM rfm_snapshots WHERE retiring_at IS NOT NULL)"
        )
    ):
        raise RuntimeError("Finish pending RFM retirement before explicit downgrade31")
    op.execute("DROP TRIGGER rfm_guard_retirement ON rfm_snapshots")
    op.execute("DROP FUNCTION rfm_guard_retirement()")
    op.execute("DROP TRIGGER rfm_guard_active_snapshot ON rfm_snapshot_state")
    op.execute("DROP FUNCTION rfm_guard_active_snapshot()")
    op.drop_column("rfm_snapshots", "retiring_at")
    for name in (
        "cleanup_last_attempt_at",
        "cleanup_next_attempt_at",
        "cleanup_last_success_at",
        "cleanup_last_error",
        "cleanup_failures",
        "cleanup_batches",
        "cleanup_deleted_clients",
        "cleanup_deleted_snapshots",
    ):
        op.drop_column("rfm_refresh_state", name)
