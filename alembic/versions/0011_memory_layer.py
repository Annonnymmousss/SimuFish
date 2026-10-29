"""The memory layer's schema: memories, their links, beliefs, core blocks, embedding cache.

Three decisions are worth reading before the DDL:

* **`halfvec(384)` rather than `vector(384)`.** Half precision halves the bytes
  per row — 768 against 1,536 — which halves the index too, and an HNSW index is
  the thing that has to stay in memory for retrieval to be fast. The cost is
  recall, and 5.3 measures it rather than assuming it.
* **No vector or FTS index here.** 5.3 builds HNSW and GIN, after the bulk load,
  because building HNSW before inserting 50k rows is both slower and worse.
  What *is* here are the indexes a correctness property depends on: the namespace
  index and the partial index over open memories.
* **Two clocks.** `valid_from` / `valid_to` are rounds — world time, when the
  remembered thing was true. `ingested_at` is a timestamp — system time, when we
  learned it. Keeping both is what lets Phase 7 close a memory instead of
  deleting it, so a question about round 5 still sees what was believed then.

Revision ID: 0011
Revises: 0010
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import HALFVEC
from sqlalchemy.dialects import postgresql

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

#: `bge-small-en-v1.5`. Stored per row as well, so a model swap is a migration
#: rather than a silent mismatch between vectors built by different encoders.
DIMENSIONS = 384


def upgrade() -> None:
    op.create_table(
        "memories",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        # Nullable: the write path inserts a memory and embeds in a batch, so a
        # row exists briefly without its vector. 5.3's index tolerates nulls.
        sa.Column("embedding", HALFVEC(DIMENSIONS), nullable=True),
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
        sa.Column("importance", sa.Integer(), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column(
            "source_event_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "provenance",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("access_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_accessed_round", sa.Integer(), nullable=True),
        sa.Column("decay", sa.Float(), server_default=sa.text("1.0"), nullable=False),
        # World time, in rounds.
        sa.Column("valid_from", sa.Integer(), nullable=False),
        sa.Column("valid_to", sa.Integer(), nullable=True),
        # System time.
        sa.Column(
            "ingested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("superseded_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("dedupe_key", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "kind IN ('observation', 'reflection', 'belief', 'semantic')", name="kind_is_known"
        ),
        sa.CheckConstraint("char_length(text) BETWEEN 1 AND 2000", name="text_is_bounded"),
        sa.CheckConstraint("importance BETWEEN 1 AND 10", name="importance_in_range"),
        sa.CheckConstraint("round >= 0 AND valid_from >= 0", name="rounds_are_not_negative"),
        sa.CheckConstraint("decay BETWEEN 0 AND 1", name="decay_is_a_fraction"),
        sa.CheckConstraint("access_count >= 0", name="access_count_is_not_negative"),
        sa.CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from", name="validity_does_not_run_backwards"
        ),
        sa.CheckConstraint(
            "superseded_by IS NULL OR superseded_by <> id", name="no_self_supersede"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_memories"),
        sa.ForeignKeyConstraint(
            ["superseded_by"],
            ["memories.id"],
            name="fk_memories_superseded_by_memories",
            ondelete="SET NULL",
        ),
        # Idempotency. A replayed round recomputes the same key and loses the
        # race to the row already there, which is what makes a replay safe
        # without the write path having to check first.
        sa.UniqueConstraint("run_id", "agent_id", "dedupe_key", name="uq_memories_dedupe"),
    )
    # A generated column rather than a trigger: the database keeps it in step and
    # there is no code path that can forget to. Weighted even with one field, so
    # adding a second (a reflection's summary) is a migration rather than a
    # re-weighting of everything already stored.
    op.execute(
        """
        ALTER TABLE memories
        ADD COLUMN search tsvector
        GENERATED ALWAYS AS (
            setweight(to_tsvector('english', coalesce(text, '')), 'A')
        ) STORED
        """
    )
    # Every query is scoped to one agent in one run, so this is the index that
    # every query uses; the round ordering is what retrieval and recency need.
    op.create_index("ix_memories_scope", "memories", ["run_id", "agent_id", "round"], unique=False)
    # Retrieval asks only for what is still true, and on a store that keeps its
    # history that is a minority of rows by round 20.
    op.create_index(
        "ix_memories_open",
        "memories",
        ["run_id", "agent_id"],
        unique=False,
        postgresql_where=sa.text("valid_to IS NULL AND superseded_by IS NULL"),
    )

    op.create_table(
        "memory_links",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "kind IN ('derived_from', 'contradicts', 'merged_into')", name="kind_is_known"
        ),
        sa.CheckConstraint("source_id <> target_id", name="no_self_link"),
        sa.PrimaryKeyConstraint("id", name="pk_memory_links"),
        # Cascade: a link to a deleted memory is not a link, and leaving it would
        # make the graph lie about what exists.
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["memories.id"],
            name="fk_memory_links_source_id_memories",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["target_id"],
            ["memories.id"],
            name="fk_memory_links_target_id_memories",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("source_id", "target_id", "kind", name="uq_memory_links_edge"),
    )
    op.create_index("ix_memory_links_source_id", "memory_links", ["source_id"], unique=False)
    op.create_index("ix_memory_links_target_id", "memory_links", ["target_id"], unique=False)

    op.create_table(
        "beliefs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("subject", sa.String(length=200), nullable=False),
        sa.Column("predicate", sa.String(length=120), nullable=False),
        sa.Column("object", sa.String(length=500), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column(
            "evidence_memory_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("updated_round", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_is_a_fraction"),
        sa.CheckConstraint("updated_round >= 0", name="round_is_not_negative"),
        sa.PrimaryKeyConstraint("id", name="pk_beliefs"),
        # One belief per (subject, predicate) per agent, so Phase 7's revision is
        # an update to a held belief rather than a second opinion sitting beside
        # the first. If keeping the history turns out to matter more than finding
        # the current value, that is a migration to a bi-temporal pair like
        # `memories` has — made then, with a reason.
        sa.UniqueConstraint("run_id", "agent_id", "subject", "predicate", name="uq_beliefs_claim"),
    )
    op.create_index("ix_beliefs_scope", "beliefs", ["run_id", "agent_id"], unique=False)

    op.create_table(
        "agent_core_memory",
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("block", sa.Text(), server_default="", nullable=False),
        sa.Column("updated_round", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        # A context budget, not a storage one: this block is in every prompt this
        # agent sends, so the schema is where the ceiling belongs.
        sa.CheckConstraint("char_length(block) <= 1000", name="block_is_bounded"),
        sa.CheckConstraint("updated_round >= 0", name="round_is_not_negative"),
        sa.PrimaryKeyConstraint("run_id", "agent_id", name="pk_agent_core_memory"),
    )

    op.create_table(
        "embedding_cache",
        # The text's hash rather than the text: the key is 64 bytes whatever the
        # input, and the cache never needs to return what was embedded.
        sa.Column("text_sha256", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("embedding", HALFVEC(DIMENSIONS), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        # Composite primary key: the same text under a different model is a
        # different vector, and conflating them is how a re-embedding migration
        # silently half-finishes.
        sa.PrimaryKeyConstraint("text_sha256", "model", name="pk_embedding_cache"),
    )


def downgrade() -> None:
    op.drop_table("embedding_cache")
    op.drop_table("agent_core_memory")
    op.drop_index("ix_beliefs_scope", table_name="beliefs")
    op.drop_table("beliefs")
    op.drop_index("ix_memory_links_target_id", table_name="memory_links")
    op.drop_index("ix_memory_links_source_id", table_name="memory_links")
    op.drop_table("memory_links")
    op.drop_index("ix_memories_open", table_name="memories")
    op.drop_index("ix_memories_scope", table_name="memories")
    op.drop_table("memories")
