"""Durable execution policy and stopping outcome.

Revision ID: 0019
Revises: 0018
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "simulation_executions",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("referee_runs.run_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("record", postgresql.JSONB(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("simulation_executions")
