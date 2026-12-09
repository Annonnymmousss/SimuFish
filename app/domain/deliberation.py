"""Per-agent proposals collected before the referee applies any world effects."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.actions import Action
from app.domain.events import Event
from app.domain.referee import RoundRequest, Submission


class RetrievedEvidence(BaseModel):
    """One memory retrieval returned for a turn, in rank order, and why.

    Kept so a decision can be inspected after the fact: `evidence_ids` holds only
    what the model cited, which says nothing about what it was shown and passed
    over. `components` are the retriever's own score parts; `citable` says the
    memory survived packing and the persona's evidence threshold, so it was
    offered to the model as something it could cite.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    memory_id: str = Field(min_length=1, max_length=64)
    score: float
    components: dict[str, float] = Field(default_factory=dict)
    citable: bool = False


class AgentDeliberation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str = Field(min_length=1, max_length=64)
    round_number: int = Field(ge=1)
    proposal: Action
    source: Literal[
        "model",
        "repair",
        "fallback",
        "not_due",
        "provider_error",
        "branch_error",
        "budget_exhausted",
    ]
    next_due_round: int | None = Field(default=None, ge=1)
    evidence_ids: tuple[str, ...] = ()
    #: Everything retrieval returned for this turn, rank order. Empty for turns
    #: that never reached retrieval, and for runs recorded before 13.3.
    retrieved: tuple[RetrievedEvidence, ...] = ()
    rejections: tuple[Event, ...] = ()
    error_code: str | None = Field(default=None, max_length=100)

    @property
    def failed(self) -> bool:
        return self.source not in {"model", "repair"}

    @model_validator(mode="after")
    def _safe_degradation(self) -> AgentDeliberation:
        if self.failed and self.proposal.action != "wait":
            raise ValueError("failed deliberation must propose wait")
        return self


class DeliberationBatch(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    request: RoundRequest
    turns: tuple[AgentDeliberation, ...]

    @property
    def failed_turns(self) -> int:
        return sum(turn.failed for turn in self.turns)

    @property
    def budget_exhausted(self) -> bool:
        return any(turn.source == "budget_exhausted" for turn in self.turns)

    @model_validator(mode="after")
    def _aligned(self) -> DeliberationBatch:
        if any(turn.round_number != self.request.round_number for turn in self.turns):
            raise ValueError("turns belong to another round")
        expected = tuple(Submission(agent_id=t.agent_id, action=t.proposal) for t in self.turns)
        if expected != self.request.actions:
            raise ValueError("request must contain exactly the collected proposals")
        return self
