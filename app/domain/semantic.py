"""Learnings belong to an immutable world version and retain their original owner."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SemanticFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=10, max_length=500)
    importance: int = Field(ge=1, le=10)
    source_memory_ids: tuple[UUID, ...] = Field(min_length=1, max_length=30)
    source_event_ids: tuple[str, ...] = Field(min_length=1)


class SemanticBatch(BaseModel):
    """One completed run's distillation for one agent; an empty batch is meaningful."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    world_id: UUID
    source_run_id: UUID
    agent_id: str = Field(min_length=1, max_length=64)
    final_round: int = Field(ge=1)
    facts: tuple[SemanticFact, ...] = Field(max_length=5)
