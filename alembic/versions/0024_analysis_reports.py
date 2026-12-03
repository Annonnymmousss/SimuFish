"""Immutable report drafts, verification audits and groundedness results."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "analysis_reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("referee_runs.run_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("draft", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column("groundedness_score", sa.Float(), nullable=True),
        sa.CheckConstraint("groundedness_score BETWEEN 0 AND 1", name="score_bounds"),
    )
    op.create_index("ix_analysis_reports_run_id", "analysis_reports", ["run_id"])


def downgrade() -> None:
    op.drop_table("analysis_reports")
