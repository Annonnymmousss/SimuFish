"""Round snapshots and leased post-commit memory delivery.

Revision ID: 0018
Revises: 0017
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "simulation_rounds",
        sa.Column("run_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("round_number", sa.Integer(), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
        sa.Column("memory_status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("lease_token", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("memory_result", postgresql.JSONB(), nullable=True),
        sa.Column("error_code", sa.String(100), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id", "round_number"],
            ["referee_rounds.run_id", "referee_rounds.round_number"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("round_number >= 1", name="simulation_round_positive"),
        sa.CheckConstraint(
            "memory_status IN ('pending','delivering','complete')", name="memory_status"
        ),
        sa.CheckConstraint(
            "(memory_status = 'delivering' AND lease_token IS NOT NULL AND lease_until IS NOT NULL) "
            "OR (memory_status <> 'delivering' AND lease_token IS NULL AND lease_until IS NULL)",
            name="memory_lease",
        ),
    )


def downgrade() -> None:
    op.drop_table("simulation_rounds")
