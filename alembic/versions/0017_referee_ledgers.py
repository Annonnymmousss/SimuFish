"""Atomic referee state, per-agent resource balances and append-only round receipts.

Revision ID: 0017
Revises: 0016
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "referee_runs",
        sa.Column("run_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("config", postgresql.JSONB(), nullable=False),
        sa.Column("state", postgresql.JSONB(), nullable=False),
    )
    op.create_table(
        "referee_balances",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("referee_runs.run_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("agent_id", sa.String(64), primary_key=True),
        sa.Column("resource", sa.String(24), primary_key=True),
        sa.Column("amount", sa.Numeric(24, 2), nullable=False),
        sa.CheckConstraint("amount BETWEEN 0 AND 1000000000000000", name="balance_bounds"),
        sa.CheckConstraint(
            "resource IN ('budget','headcount','attention','inventory','credibility')",
            name="balance_resource",
        ),
        sa.CheckConstraint("resource <> 'credibility' OR amount <= 1", name="credibility_bounds"),
        sa.CheckConstraint(
            "resource NOT IN ('inventory','headcount') OR amount = trunc(amount)",
            name="integral_resources",
        ),
    )
    op.create_table(
        "referee_rounds",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("referee_runs.run_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("round_number", sa.Integer(), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint("round_number >= 1", name="round_positive"),
    )
    op.create_table(
        "referee_entries",
        sa.Column("run_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("round_number", sa.Integer(), primary_key=True),
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.String(64), nullable=False),
        sa.Column("resource", sa.String(24), nullable=False),
        sa.Column("before", sa.Numeric(24, 2), nullable=False),
        sa.Column("after", sa.Numeric(24, 2), nullable=False),
        sa.Column("delta", sa.Numeric(24, 2), nullable=False),
        sa.Column("event_id", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "round_number"],
            ["referee_rounds.run_id", "referee_rounds.round_number"],
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            '"before" BETWEEN 0 AND 1000000000000000 AND "after" BETWEEN 0 AND 1000000000000000',
            name="entry_bounds",
        ),
        sa.CheckConstraint('delta = "after" - "before"', name="entry_arithmetic"),
    )


def downgrade() -> None:
    for table in ("referee_entries", "referee_rounds", "referee_balances", "referee_runs"):
        op.drop_table(table)
