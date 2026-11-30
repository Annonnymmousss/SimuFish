"""Durable immutable repeat-group membership and paired-condition linkage."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "repeat_groups",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "paired_with",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("repeat_groups.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("plan", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint("id != paired_with", name="not_self_paired"),
    )


def downgrade() -> None:
    op.drop_table("repeat_groups")
