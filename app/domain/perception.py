"""Visibility-first planning for bounded, agent-specific round-start feeds."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.domain.events import MAX_SUMMARY_CHARS, Event, EventType, Visibility, audience_for
from app.domain.memory import MemoryScope


class PerceptionConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_items: int = Field(default=12, ge=2, le=64, strict=True)
    compaction_batch_size: int = Field(default=8, ge=2, le=32, strict=True)


class FeedEvent(BaseModel):
    """Safe event projection: inspector payloads and other DM recipients stay out."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    round: int = Field(ge=0)
    actor_id: str = Field(min_length=1, max_length=64)
    type: EventType
    visibility: Visibility
    summary: str = Field(min_length=1, max_length=MAX_SUMMARY_CHARS)

    @classmethod
    def from_event(cls, event: Event) -> FeedEvent:
        return cls(**event.model_dump(include=set(cls.model_fields)))


class PerceptionPlan(BaseModel):
    """Internal plan, not a prompt: overflow must be compacted before delivery."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recent: tuple[FeedEvent, ...]
    overflow: tuple[FeedEvent, ...]


class FeedSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(min_length=20, max_length=900)
    event_count: int = Field(ge=1)
    first_round: int = Field(ge=0)
    last_round: int = Field(ge=0)
    # Auditable against the filtered projection of the append-only source log.
    # A fixed-size digest avoids an unbounded source-ID list in the prompt.
    source_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class PerceptionSlice(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: MemoryScope
    round_number: int = Field(ge=1)
    last_action_round: int | None
    recent: tuple[FeedEvent, ...]
    summary: FeedSummary | None = None

    def render(self) -> str:
        """Only bounded, visible feed data; no raw overflow or inspector payloads."""
        return self.model_dump_json(include={"summary", "recent"})


def plan_perception(
    events: Sequence[Event],
    *,
    agent_id: str,
    roster: Collection[str],
    round_number: int,
    last_action_round: int | None,
    config: PerceptionConfig,
) -> PerceptionPlan:
    """Include [last action, current round); first action also sees round zero.

    Actions in round R deliberate before R's outcomes exist. Their next feed
    must include those outcomes, even when they act again in R+1.
    The caller supplies a run-scoped snapshot, never a concatenation of run logs.
    """
    if isinstance(round_number, bool) or not isinstance(round_number, int) or round_number < 1:
        raise ValueError("round_number must be a positive integer")
    if last_action_round is not None and (
        isinstance(last_action_round, bool)
        or not isinstance(last_action_round, int)
        or not 1 <= last_action_round < round_number
    ):
        raise ValueError("last action must be a positive round before the current round")
    if len(set(roster)) != len(roster) or agent_id not in roster:
        raise ValueError("perception requires a unique roster containing this agent")
    visible: dict[str, FeedEvent] = {}
    for event in events:
        if not (last_action_round or 0) <= event.round < round_number:
            continue
        if agent_id not in audience_for(event, roster):
            continue
        projected = FeedEvent.from_event(event)
        previous = visible.get(event.id)
        if previous is not None and previous != projected:
            raise ValueError("visible event ID has conflicting content")
        visible[event.id] = projected
    ordered = tuple(sorted(visible.values(), key=lambda event: (event.round, event.id)))
    if len(ordered) <= config.max_items:
        return PerceptionPlan(recent=ordered, overflow=())
    # One item is reserved for an actual summary of every older visible event.
    keep = config.max_items - 1
    return PerceptionPlan(recent=ordered[-keep:], overflow=ordered[:-keep])
