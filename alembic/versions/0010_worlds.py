"""Worlds: approved, versioned, and insert-only.

There is no `updated_at` and no code path that issues an UPDATE against this
table. A world is what a run cites, so changing one would change the meaning of
every result that referenced it; editing inserts the next version instead. The
unique constraint on (scenario_id, version) is what makes that a database fact
rather than a convention.

Revision ID: 0010
Revises: 0009
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "worlds",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scenario_id", postgresql.UUID(as_uuid=True), nullable=False),
        # Which build produced it, so a world can be traced back to the extraction
        # and the review decisions that made it.
        sa.Column("build_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("entities", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("relationships", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("rules", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "agent_profiles",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        # Not nullable: only approved worlds are stored at all. A draft lives in
        # its build's checkpoint, which is the one place it can be edited.
        sa.Column("approved_by", sa.String(length=120), nullable=False),
        sa.Column(
            "approved_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("version >= 1", name="version_from_one"),
        sa.CheckConstraint("jsonb_array_length(entities) > 0", name="entities_not_empty"),
        sa.PrimaryKeyConstraint("id", name="pk_worlds"),
        sa.UniqueConstraint("scenario_id", "version", name="uq_worlds_scenario_version"),
    )
    op.create_index("ix_worlds_scenario_id", "worlds", ["scenario_id"], unique=False)
    op.create_index("ix_worlds_build_id", "worlds", ["build_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_worlds_build_id", table_name="worlds")
    op.drop_index("ix_worlds_scenario_id", table_name="worlds")
    op.drop_table("worlds")
