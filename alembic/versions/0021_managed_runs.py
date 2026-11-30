"""Managed run inputs and cooperative control intent.

Revision ID: 0021
Revises: 0020
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "managed_runs",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("referee_runs.run_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("options", postgresql.JSONB(), nullable=False),
        sa.Column("intent", sa.String(16), nullable=False, server_default="running"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sealed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint("intent IN ('running','paused','cancelled')", name="control_intent"),
        sa.CheckConstraint("revision >= 0", name="control_revision"),
    )


def downgrade() -> None:
    op.drop_table("managed_runs")
