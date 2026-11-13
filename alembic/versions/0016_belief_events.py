"""Persist belief-change events atomically with revised confidence.

Revision ID: 0016
Revises: 0015
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "belief_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.String(64), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("event", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint("round >= 0", name="round_not_negative"),
    )
    op.create_index("ix_belief_events_run_id", "belief_events", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_belief_events_run_id", table_name="belief_events")
    op.drop_table("belief_events")
