"""Durable RFM debounce/cleanup intent only; no backfill or deletion."""

from alembic import op
import sqlalchemy as sa

revision = "20261116_30"
down_revision = "20261114_29"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "rfm_refresh_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("observed", sa.JSON(), nullable=True),
        sa.Column("stable_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleanup_pending", sa.Boolean(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_rfm_refresh_singleton"),
    )


def downgrade():
    op.drop_table("rfm_refresh_state")
