"""SQLAlchemy ORM models. These are storage shapes, not domain objects."""

from __future__ import annotations

import uuid
from datetime import date as date_type
from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infra.db import Base

#: `bge-small-en-v1.5`, and the one number every vector column agrees on.
EMBEDDING_DIMENSIONS = 384


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class LLMDailyUsageRow(Base):
    """Requests-per-day counters, persisted so a restart cannot reset a free-tier quota."""

    __tablename__ = "llm_daily_usage"

    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    model: Mapped[str] = mapped_column(String(128), primary_key=True)
    #: Date in the model's own reset timezone (see ModelSpec.rpd_reset_tz).
    usage_date: Mapped[date_type] = mapped_column(Date, primary_key=True)
    request_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sql_text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ToolCallRow(Base):
    """One tool invocation. Doubles as the idempotency record for mutating tools."""

    __tablename__ = "tool_calls"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "round", "agent_id", "tool", "args_hash", name="uq_tool_calls_identity"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    round: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sql_text("0"))
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    args_hash: Mapped[str] = mapped_column(String(32), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(48))
    #: The rest of the envelope, so a replay reproduces the original exactly.
    message: Mapped[str | None] = mapped_column(Text)
    retryable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sql_text("false")
    )
    #: Kept only for mutating calls, which is what a replay needs to return.
    data: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TokenLedgerRow(Base):
    """One row per model call: tokens, cost, outcome, and who it belongs to."""

    __tablename__ = "token_ledger"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    #: Null for calls made outside a run (world building, smoke tests).
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    agent_id: Mapped[str | None] = mapped_column(String(64))
    task: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    #: "ok", "cache_hit", or the error code of a terminal failure.
    outcome: Mapped[str] = mapped_column(String(48), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    failed_over: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: What the call would have cost on a paid tier; we run on free tiers.
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False)
    estimated_usage: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: Which prompt template version produced this call (see app/agents/prompts).
    prompt_version: Mapped[str | None] = mapped_column(String(128), index=True)
    #: Attempt index within a structured call; see CostRollup.structured_first_pass_rate.
    structured_attempt: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LLMCacheRow(Base):
    """One recorded model response, keyed by everything that can change the answer."""

    __tablename__ = "llm_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    finish_reason: Mapped[str | None] = mapped_column(String(64))
    truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sql_text("false")
    )
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_usage: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sql_text("false")
    )
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    #: The request as recorded, for debugging a surprising replay.
    request: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    hits: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sql_text("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MemoryRow(Base):
    """One thing an agent remembers.

    Two clocks: `valid_from`/`valid_to` are rounds — when the remembered thing was
    true of the world — while `ingested_at` is when we learned it. Revision closes
    a row rather than editing it, so a question asked of round 5 still sees what
    was believed then.

    `embedding` is `halfvec`: half the bytes per row, half the index, and the
    index is the thing that has to stay in memory for retrieval to be quick. What
    that costs in recall is 5.3's measurement rather than this file's assumption.
    """

    __tablename__ = "memories"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('observation', 'reflection', 'belief', 'semantic', 'summary')",
            name="kind_is_known",
        ),
        CheckConstraint("char_length(text) BETWEEN 1 AND 2000", name="text_is_bounded"),
        CheckConstraint("importance BETWEEN 1 AND 10", name="importance_in_range"),
        CheckConstraint("round >= 0 AND valid_from >= 0", name="rounds_are_not_negative"),
        CheckConstraint("decay BETWEEN 0 AND 1", name="decay_is_a_fraction"),
        CheckConstraint("access_count >= 0", name="access_count_is_not_negative"),
        CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from", name="validity_does_not_run_backwards"
        ),
        CheckConstraint("superseded_by IS NULL OR superseded_by <> id", name="no_self_supersede"),
        UniqueConstraint("run_id", "agent_id", "dedupe_key", name="uq_memories_dedupe"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    #: Nullable while a batch is in flight: the row is written, then embedded.
    embedding: Mapped[list[float] | None] = mapped_column(
        HALFVEC(EMBEDDING_DIMENSIONS), nullable=True
    )
    embedding_model: Mapped[str | None] = mapped_column(String(128))
    importance: Mapped[int] = mapped_column(Integer, nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    source_event_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=sql_text("'[]'::jsonb")
    )
    provenance: Mapped[dict[str, object]] = mapped_column(
        JSONB, nullable=False, server_default=sql_text("'{}'::jsonb")
    )
    access_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=sql_text("0"))
    last_accessed_round: Mapped[int | None] = mapped_column(Integer)
    decay: Mapped[float] = mapped_column(Float, nullable=False, server_default=sql_text("1.0"))
    valid_from: Mapped[int] = mapped_column(Integer, nullable=False)
    valid_to: Mapped[int | None] = mapped_column(Integer)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("memories.id", ondelete="SET NULL")
    )
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)


class WorldSemanticMemoryRow(Base):
    """Immutable per-agent batches, including empty completed distillations."""

    __tablename__ = "world_semantic_memory"
    __table_args__ = (
        UniqueConstraint("world_id", "source_run_id", "agent_id", name="uq_semantic_batch"),
        CheckConstraint("final_round >= 1", name="final_round_positive"),
        CheckConstraint("jsonb_array_length(facts) <= 5", name="facts_bounded"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    world_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("worlds.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    final_round: Mapped[int] = mapped_column(Integer, nullable=False)
    facts: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RunMemorySeedRow(Base):
    """A startup manifest freezes even an empty import against later world learning."""

    __tablename__ = "run_memory_seeds"

    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    world_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("worlds.id", ondelete="CASCADE"), nullable=False
    )
    carry_memory: Mapped[bool] = mapped_column(Boolean, nullable=False)
    agents: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    batch_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)


class MemoryLinkRow(Base):
    """An edge between two memories: how one came from, or contradicts, another."""

    __tablename__ = "memory_links"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('derived_from', 'contradicts', 'merged_into')", name="kind_is_known"
        ),
        CheckConstraint("source_id <> target_id", name="no_self_link"),
        UniqueConstraint("source_id", "target_id", "kind", name="uq_memory_links_edge"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("memories.id", ondelete="CASCADE"), nullable=False
    )
    target_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("memories.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BeliefEventRow(Base):
    """Private, durable belief-change timeline, committed with the belief."""

    __tablename__ = "belief_events"
    __table_args__ = (CheckConstraint("round >= 0", name="round_not_negative"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, Identity(), nullable=False)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    event: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class BeliefRow(Base):
    """What an agent holds to be true, as a revisable triple.

    Unique on `(run, agent, subject, predicate)` so Phase 7's revision finds the
    held belief and updates it, rather than filing a second opinion beside it.
    """

    __tablename__ = "beliefs"
    __table_args__ = (
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence_is_a_fraction"),
        CheckConstraint("updated_round >= 0", name="round_is_not_negative"),
        UniqueConstraint("run_id", "agent_id", "subject", "predicate", name="uq_beliefs_claim"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    predicate: Mapped[str] = mapped_column(String(120), nullable=False)
    object: Mapped[str] = mapped_column(String(500), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    evidence_memory_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=sql_text("'[]'::jsonb")
    )
    updated_round: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AgentCoreMemoryRow(Base):
    """The one block always in an agent's context. Bounded by the schema, because
    the bound is a context budget rather than a storage one."""

    __tablename__ = "agent_core_memory"
    __table_args__ = (
        CheckConstraint("char_length(block) <= 1000", name="block_is_bounded"),
        CheckConstraint("updated_round >= 0", name="round_is_not_negative"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    block: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    updated_round: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sql_text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class EmbeddingCacheRow(Base):
    """A vector by the hash of what produced it, per model.

    The model is in the key because the same text under a different encoder is a
    different vector, and conflating them is how a re-embedding migration
    silently half-finishes.
    """

    __tablename__ = "embedding_cache"

    text_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    model: Mapped[str] = mapped_column(String(128), primary_key=True)
    embedding: Mapped[list[float]] = mapped_column(HALFVEC(EMBEDDING_DIMENSIONS), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WorldRow(Base):
    """An approved world. **Insert-only** — no `updated_at`, and no repository
    method that issues an UPDATE.

    A world is what a run cites, so editing one would change the meaning of every
    result that referenced it. Editing therefore inserts the next version, and the
    unique constraint on `(scenario_id, version)` makes that a database fact
    rather than a convention someone has to remember.
    """

    __tablename__ = "worlds"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_from_one"),
        CheckConstraint("jsonb_array_length(entities) > 0", name="entities_not_empty"),
        UniqueConstraint("scenario_id", "version", name="uq_worlds_scenario_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    scenario_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    #: The build this world came out of, so it can be traced to its extraction.
    build_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    entities: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    relationships: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    rules: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)
    agent_profiles: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, nullable=False, server_default=sql_text("'[]'::jsonb")
    )
    #: Not nullable: only approved worlds are stored. A draft lives in its build's
    #: checkpoint, which is the one place it can still be changed.
    approved_by: Mapped[str] = mapped_column(String(120), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ScenarioRow(Base, TimestampMixin):
    __tablename__ = "scenarios"
    __table_args__ = (
        CheckConstraint("char_length(title) > 0", name="title_not_empty"),
        CheckConstraint("jsonb_array_length(seed_docs) <= 5", name="max_five_seed_docs"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    seed_docs: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=sql_text("'[]'::jsonb")
    )


class RefereeRunRow(Base):
    __tablename__ = "referee_runs"
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    state: Mapped[dict] = mapped_column(JSONB, nullable=False)


class RefereeBalanceRow(Base):
    __tablename__ = "referee_balances"
    __table_args__ = (
        CheckConstraint("amount BETWEEN 0 AND 1000000000000000", name="balance_bounds"),
        CheckConstraint(
            "resource IN ('budget','headcount','attention','inventory','credibility')",
            name="balance_resource",
        ),
        CheckConstraint("resource <> 'credibility' OR amount <= 1", name="credibility_bounds"),
        CheckConstraint(
            "resource NOT IN ('inventory','headcount') OR amount = trunc(amount)",
            name="integral_resources",
        ),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("referee_runs.run_id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    resource: Mapped[str] = mapped_column(String(24), primary_key=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)


class RefereeRoundRow(Base):
    __tablename__ = "referee_rounds"
    __table_args__ = (CheckConstraint("round_number >= 1", name="round_positive"),)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("referee_runs.run_id", ondelete="CASCADE"), primary_key=True
    )
    round_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[dict] = mapped_column(JSONB, nullable=False)


class RefereeEntryRow(Base):
    __tablename__ = "referee_entries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "round_number"],
            ["referee_rounds.run_id", "referee_rounds.round_number"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            '"before" BETWEEN 0 AND 1000000000000000 AND "after" BETWEEN 0 AND 1000000000000000',
            name="entry_bounds",
        ),
        CheckConstraint('delta = "after" - "before"', name="entry_arithmetic"),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    round_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    resource: Mapped[str] = mapped_column(String(24), nullable=False)
    before: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)
    after: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)
    delta: Mapped[Decimal] = mapped_column(Numeric(24, 2), nullable=False)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)


class SimulationRoundRow(Base):
    __tablename__ = "simulation_rounds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "round_number"],
            ["referee_rounds.run_id", "referee_rounds.round_number"],
            ondelete="CASCADE",
        ),
        CheckConstraint("round_number >= 1", name="simulation_round_positive"),
        CheckConstraint(
            "memory_status IN ('pending','delivering','complete')", name="memory_status"
        ),
        CheckConstraint(
            "(memory_status = 'delivering' AND lease_token IS NOT NULL "
            "AND lease_until IS NOT NULL) "
            "OR (memory_status <> 'delivering' AND lease_token IS NULL AND lease_until IS NULL)",
            name="memory_lease",
        ),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    round_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    memory_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    memory_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)


class SimulationExecutionRow(Base):
    __tablename__ = "simulation_executions"
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("referee_runs.run_id", ondelete="CASCADE"), primary_key=True
    )
    record: Mapped[dict] = mapped_column(JSONB, nullable=False)


class RunStreamRow(Base):
    __tablename__ = "run_stream"
    __table_args__ = (
        UniqueConstraint("run_id", "key", name="run_stream_key"),
        CheckConstraint("sequence >= 1", name="stream_sequence_positive"),
        CheckConstraint("round_number >= 0", name="stream_round_nonnegative"),
        CheckConstraint(
            "kind IN ('round_started','action','event','belief_changed',"
            "'metrics','round_done','run_done','error')",
            name="stream_kind",
        ),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("referee_runs.run_id", ondelete="CASCADE"), primary_key=True
    )
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    key: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    round_number: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[dict] = mapped_column(JSONB, nullable=False)


class ManagedRunRow(Base):
    __tablename__ = "managed_runs"
    __table_args__ = (
        CheckConstraint("intent IN ('running','paused','cancelled')", name="control_intent"),
        CheckConstraint("revision >= 0", name="control_revision"),
        CheckConstraint(
            "(config IS NULL AND config_hash IS NULL) OR "
            "(config IS NOT NULL AND config_hash IS NOT NULL AND length(config_hash) = 64)",
            name="provenance_pair",
        ),
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("referee_runs.run_id", ondelete="CASCADE"), primary_key=True
    )
    options: Mapped[dict] = mapped_column(JSONB, nullable=False)
    intent: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sealed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    config: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    config_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


class RepeatGroupRow(Base):
    __tablename__ = "repeat_groups"
    __table_args__ = (CheckConstraint("id != paired_with", name="not_self_paired"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    paired_with: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("repeat_groups.id", ondelete="RESTRICT"), nullable=True
    )
    plan: Mapped[dict] = mapped_column(JSONB, nullable=False)


class AnalysisReportRow(Base):
    __tablename__ = "analysis_reports"
    __table_args__ = (CheckConstraint("groundedness_score BETWEEN 0 AND 1", name="score_bounds"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("referee_runs.run_id", ondelete="CASCADE"), nullable=False, index=True
    )
    draft: Mapped[dict] = mapped_column(JSONB, nullable=False)
    result: Mapped[dict] = mapped_column(JSONB, nullable=False)
    groundedness_score: Mapped[float | None] = mapped_column(Float, nullable=True)
