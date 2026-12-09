"""Read models for the agent and decision inspectors (13.3)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.memory import Belief, CoreMemory, Memory
from app.domain.world import AgentProfile

RetrievalMode = Literal["hybrid", "degraded_recency"]


class AgentInspection(BaseModel):
    """One agent's profile and its current memory state.

    Core memory and beliefs are stored as their latest revision only, so this is
    the state at the end of what has run, not at an arbitrary past round.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    profile: AgentProfile
    core: CoreMemory
    beliefs: tuple[Belief, ...]
    memory_count: int = Field(ge=0)
    final_round: int = Field(ge=0)
    #: The retrieval weights this agent deliberates with: its traits, after the
    #: run's persona controls. The preview's sliders start here.
    weights: dict[str, float]
    retrieval: RetrievalMode


class MemoryPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    items: tuple[Memory, ...]
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(ge=1)


class PreviewHit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    memory: Memory
    score: float
    components: dict[str, float]


class RetrievalPreview(BaseModel):
    """What the agent's retrieval would return for a query under given weights."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    as_of_round: int = Field(ge=0)
    retrieval: RetrievalMode
    hits: tuple[PreviewHit, ...]
