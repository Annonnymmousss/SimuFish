"""SQLAlchemy ORM models. These are storage shapes, not domain objects."""

from __future__ import annotations

import uuid
from datetime import date as date_type
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infra.db import Base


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
