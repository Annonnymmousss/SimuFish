"""Pure, replayable active-set selection. Commit the returned activations with the round.

Scores must come from visible events only (perception owns that boundary in 10.2).
The scheduler never reads event text, calls a model or mutates run state.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from math import ceil
from random import Random
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.domain.world import AgentProfile

PolicyName = Literal["round_robin", "salience", "random"]


def patience_cadence(patience: float) -> int:
    """The same 1-5-round minimum interval used by the persona runtime."""
    return 1 + int(4 * patience)


class SchedulerAgent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    agent_id: str = Field(min_length=1, max_length=64)
    patience: float = Field(default=0.5, ge=0, le=1)
    relevance: float = Field(default=0, ge=0, le=1)
    last_selected_round: int | None = Field(default=None, ge=1, strict=True)

    @classmethod
    def from_profile(
        cls,
        profile: AgentProfile,
        *,
        relevance: float = 0,
        last_selected_round: int | None = None,
    ) -> SchedulerAgent:
        return cls(
            agent_id=profile.agent_id,
            patience=profile.traits.get("patience", 0.5),
            relevance=relevance,
            last_selected_round=last_selected_round,
        )

    @property
    def score(self) -> float:
        # More patient agents respond less urgently to otherwise identical events.
        return self.relevance * (1 - self.patience)


class SchedulerConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    policy: PolicyName = "round_robin"
    active_set_size: int = Field(default=4, ge=4, le=6, strict=True)
    max_wait_rounds: int = Field(default=8, ge=1, strict=True)
    seed: int = Field(default=7, ge=0, strict=True)


class SelectionPolicy(Protocol):
    def rank(
        self, agents: tuple[SchedulerAgent, ...], *, seed: int, round_number: int
    ) -> tuple[SchedulerAgent, ...]: ...


class RoundRobinPolicy:
    def rank(
        self, agents: tuple[SchedulerAgent, ...], *, seed: int, round_number: int
    ) -> tuple[SchedulerAgent, ...]:
        # Longest waiting first; ID breaks ties without depending on input order.
        return tuple(sorted(agents, key=lambda a: (a.last_selected_round or 0, a.agent_id)))


class SaliencePolicy:
    def rank(
        self, agents: tuple[SchedulerAgent, ...], *, seed: int, round_number: int
    ) -> tuple[SchedulerAgent, ...]:
        return tuple(sorted(agents, key=lambda a: (-a.score, a.agent_id)))


class RandomPolicy:
    def rank(
        self, agents: tuple[SchedulerAgent, ...], *, seed: int, round_number: int
    ) -> tuple[SchedulerAgent, ...]:
        ordered = sorted(agents, key=lambda a: a.agent_id)
        # No process-randomized hash or mutable/global RNG state to checkpoint.
        digest = hashlib.sha256(f"scheduler-v1:{seed}:{round_number}".encode()).digest()
        Random(int.from_bytes(digest, "big")).shuffle(ordered)
        return tuple(ordered)


POLICIES: dict[PolicyName, SelectionPolicy] = {
    "round_robin": RoundRobinPolicy(),
    "salience": SaliencePolicy(),
    "random": RandomPolicy(),
}


class Selection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_id: str
    reason: Literal["fairness", "round_robin", "salience", "random"]
    waited_rounds: int
    relevance: float
    patience: float
    score: float


class Schedule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    round_number: int
    policy: PolicyName
    seed: int
    active_set_size: int
    max_wait_rounds: int
    fairness_threshold: int
    selections: tuple[Selection, ...]
    cooling_down: tuple[str, ...]


class Scheduler:
    """Select at most 4-6 due agents, with a conservative bounded-wait guarantee.

    Round numbering starts at one. A fixed roster and consecutive committed
    rounds are required. Inputs carry the last *selection*, including failed turns;
    callers persist that history with the round, not while merely previewing it.
    """

    def __init__(self, config: SchedulerConfig) -> None:
        self.config = config

    def select(self, agents: Sequence[SchedulerAgent], *, round_number: int) -> Schedule:
        if isinstance(round_number, bool) or not isinstance(round_number, int) or round_number < 1:
            raise ValueError("round_number must be a positive integer")
        roster = tuple(agents)
        if not roster or len({a.agent_id for a in roster}) != len(roster):
            raise ValueError("scheduler requires a nonempty roster with unique agent IDs")
        if any((a.last_selected_round or 0) >= round_number for a in roster):
            raise ValueError("selection history must precede the requested round")
        batches = ceil(len(roster) / self.config.active_set_size)
        # Begin the oldest-first rescue queue early enough to drain a whole roster.
        # Its members are all past their cadence, so no slot in that queue is lost.
        threshold = self.config.max_wait_rounds - batches + 1
        minimum = max(patience_cadence(a.patience) for a in roster) + batches - 1
        if self.config.max_wait_rounds < minimum:
            raise ValueError(f"max_wait_rounds must be at least {minimum} for this roster/cadence")
        ages = {a.agent_id: round_number - (a.last_selected_round or 0) for a in roster}
        if max(ages.values()) > self.config.max_wait_rounds:
            raise ValueError("history already violates the fairness bound; cannot repair silently")
        eligible = tuple(
            a
            for a in roster
            if a.last_selected_round is None or ages[a.agent_id] >= patience_cadence(a.patience)
        )
        rescue = sorted(
            (a for a in eligible if ages[a.agent_id] >= threshold),
            key=lambda a: (a.last_selected_round or 0, a.agent_id),
        )
        rescued = {a.agent_id for a in rescue}
        preferred = POLICIES[self.config.policy].rank(
            tuple(a for a in eligible if a.agent_id not in rescued),
            seed=self.config.seed,
            round_number=round_number,
        )
        chosen = (*rescue, *preferred)[: self.config.active_set_size]
        return Schedule(
            round_number=round_number,
            policy=self.config.policy,
            seed=self.config.seed,
            active_set_size=self.config.active_set_size,
            max_wait_rounds=self.config.max_wait_rounds,
            fairness_threshold=threshold,
            selections=tuple(
                Selection(
                    agent_id=a.agent_id,
                    reason="fairness" if a.agent_id in rescued else self.config.policy,
                    waited_rounds=ages[a.agent_id],
                    relevance=a.relevance,
                    patience=a.patience,
                    score=a.score,
                )
                for a in chosen
            ),
            cooling_down=tuple(sorted(a.agent_id for a in roster if a not in eligible)),
        )
