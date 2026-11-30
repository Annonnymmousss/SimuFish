"""Commit-ordered run event journal for SSE replay.

Revision ID: 0020
Revises: 0019
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "run_stream",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("referee_runs.run_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("sequence", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("round_number", sa.Integer(), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("run_id", "key", name="run_stream_key"),
        sa.CheckConstraint("sequence >= 1", name="stream_sequence_positive"),
        sa.CheckConstraint("round_number >= 0", name="stream_round_nonnegative"),
        sa.CheckConstraint(
            "kind IN ('round_started','action','event','belief_changed','metrics','round_done','run_done','error')",
            name="stream_kind",
        ),
    )


def downgrade() -> None:
    op.drop_table("run_stream")
