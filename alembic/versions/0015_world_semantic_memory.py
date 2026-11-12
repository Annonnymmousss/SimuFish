"""World-scoped learnings and immutable run-start import manifests.

Revision ID: 0015
Revises: 0014
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "world_semantic_memory",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "world_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("worlds.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_run_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.String(64), nullable=False),
        sa.Column("final_round", sa.Integer(), nullable=False),
        sa.Column("facts", pg.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("world_id", "source_run_id", "agent_id", name="uq_semantic_batch"),
        sa.CheckConstraint("final_round >= 1", name="final_round_positive"),
        sa.CheckConstraint("jsonb_array_length(facts) <= 5", name="facts_bounded"),
    )
    op.create_index("ix_world_semantic_memory_world_id", "world_semantic_memory", ["world_id"])
    op.create_table(
        "run_memory_seeds",
        sa.Column("run_id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "world_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("worlds.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("carry_memory", sa.Boolean(), nullable=False),
        sa.Column("agents", pg.JSONB(), nullable=False),
        sa.Column("batch_ids", pg.JSONB(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("run_memory_seeds")
    op.drop_index("ix_world_semantic_memory_world_id", table_name="world_semantic_memory")
    op.drop_table("world_semantic_memory")
