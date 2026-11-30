"""Incremental round metrics and audience-derived social exposure, never inferred trust."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.cost import LedgerEntry
from app.domain.deliberation import AgentDeliberation, DeliberationBatch
from app.domain.events import audience_for
from app.domain.referee import RefereeState, RoundResult
from app.domain.scheduling import Schedule
from app.domain.world import Resource


class Value(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TokenUsage(Value):
    calls: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    billable_tokens: int = Field(default=0, ge=0)
    cache_hits: int = Field(default=0, ge=0)
    estimated_calls: int = Field(default=0, ge=0)

    @classmethod
    def of(cls, entries: Sequence[LedgerEntry]) -> TokenUsage:
        return cls(
            calls=len(entries),
            input_tokens=sum(e.input_tokens for e in entries),
            output_tokens=sum(e.output_tokens for e in entries),
            billable_tokens=sum(e.billable_tokens for e in entries),
            cache_hits=sum(e.cache_hit for e in entries),
            estimated_calls=sum(e.estimated_usage for e in entries),
        )

    def since(self, previous: TokenUsage) -> TokenUsage:
        delta = {k: getattr(self, k) - getattr(previous, k) for k in type(self).model_fields}
        if any(value < 0 for value in delta.values()):
            raise ValueError("ledger is missing prior run history; persistent usage is required")
        return TokenUsage(**delta)


class AudienceReceipt(Value):
    event_id: str
    actor_id: str
    viewers: tuple[str, ...]

    @property
    def external_reach(self) -> int:
        return len(set(self.viewers) - {self.actor_id})


class Exposure(Value):
    observer: str
    actor: str
    events: int = Field(ge=1)


class RoundMetrics(Value):
    round_actions: int
    round_accepted: int
    round_rejected: int
    round_failed_turns: int
    cumulative_actions: int
    cumulative_accepted: int
    cumulative_rejected: int
    cumulative_events: int
    actions_by_type: dict[str, int]
    events_by_visibility: dict[str, int]
    resource_totals: dict[Resource, Decimal]


class RoundSnapshot(Value):
    result: RoundResult
    schedule: Schedule
    turns: tuple[AgentDeliberation, ...] = ()
    metrics: RoundMetrics
    audiences: tuple[AudienceReceipt, ...]
    exposures: tuple[Exposure, ...]
    reach_by_actor: dict[str, int]
    last_selected_rounds: dict[str, int]
    last_action_rounds: dict[str, int]
    usage_total: TokenUsage
    usage_round: TokenUsage


def batch_fingerprint(batch: DeliberationBatch, schedule: Schedule) -> str:
    data = batch.model_dump(mode="json")
    data["turns"] = sorted(data["turns"], key=lambda t: t["agent_id"])
    data["request"]["actions"] = sorted(data["request"]["actions"], key=lambda t: t["agent_id"])
    text = json.dumps(
        {"batch": data, "schedule": schedule.model_dump(mode="json")},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(text.encode()).hexdigest()


def make_snapshot(
    batch: DeliberationBatch,
    schedule: Schedule,
    result: RoundResult,
    *,
    before: RefereeState,
    roster: Sequence[str],
    usage: TokenUsage,
    previous: RoundSnapshot | None = None,
) -> RoundSnapshot:
    if (result.run_id, result.round_number, result.fingerprint) != (
        batch.request.run_id,
        batch.request.round_number,
        batch.request.fingerprint,
    ):
        raise ValueError("snapshot result must match its deliberation batch")
    if before.run_id != result.run_id or before.round_number + 1 != result.round_number:
        raise ValueError("snapshot requires the immediately preceding run state")
    if schedule.round_number != result.round_number or {t.agent_id for t in batch.turns} != {
        s.agent_id for s in schedule.selections
    }:
        raise ValueError("active set must match the collected turns")
    if previous is not None and previous.result.state != before:
        raise ValueError("previous snapshot does not match the current run state")
    if previous is None and result.round_number != 1:
        raise ValueError("later rounds require a previous snapshot")
    old = previous.metrics if previous else None
    actions = dict(old.actions_by_type) if old else {}
    visibility = dict(old.events_by_visibility) if old else {}
    totals: dict[Resource, Decimal] = dict(old.resource_totals) if old else {}
    if old is None:
        for balances in before.balances.values():
            for resource, amount in balances.items():
                totals[resource] = totals.get(resource, Decimal(0)) + amount
    for resolution in result.resolutions:
        action = resolution.action.action
        actions[action] = actions.get(action, 0) + 1
        for entry in resolution.entries:
            totals[entry.resource] = totals.get(entry.resource, Decimal(0)) + entry.delta
        visibility_key = resolution.event.visibility
        visibility[visibility_key] = visibility.get(visibility_key, 0) + 1
    accepted = sum(r.accepted for r in result.resolutions)
    rejected = len(result.resolutions) - accepted
    audiences = tuple(
        AudienceReceipt(
            event_id=e.id, actor_id=e.actor_id, viewers=tuple(sorted(audience_for(e, roster)))
        )
        for e in result.events
    )
    counts = {(e.observer, e.actor): e.events for e in previous.exposures} if previous else {}
    for receipt in audiences:
        if receipt.actor_id not in roster:
            continue
        for viewer in receipt.viewers:
            if viewer != receipt.actor_id:
                key = (viewer, receipt.actor_id)
                counts[key] = counts.get(key, 0) + 1
    exposures = tuple(
        Exposure(observer=observer, actor=actor, events=count)
        for (observer, actor), count in sorted(counts.items())
    )
    reach = {actor: len({e.observer for e in exposures if e.actor == actor}) for actor in roster}
    selected = dict(previous.last_selected_rounds) if previous else {}
    acted = dict(previous.last_action_rounds) if previous else {}
    for turn in batch.turns:
        selected[turn.agent_id] = result.round_number
        if turn.source in {"model", "repair", "fallback", "provider_error"}:
            acted[turn.agent_id] = result.round_number
    prior_usage = previous.usage_total if previous else TokenUsage()
    return RoundSnapshot(
        result=result,
        schedule=schedule,
        turns=batch.turns,
        metrics=RoundMetrics(
            round_actions=len(result.resolutions),
            round_accepted=accepted,
            round_rejected=rejected,
            round_failed_turns=batch.failed_turns,
            cumulative_actions=(old.cumulative_actions if old else 0) + len(result.resolutions),
            cumulative_accepted=(old.cumulative_accepted if old else 0) + accepted,
            cumulative_rejected=(old.cumulative_rejected if old else 0) + rejected,
            cumulative_events=(old.cumulative_events if old else 0) + len(result.events),
            actions_by_type=actions,
            events_by_visibility=visibility,
            resource_totals=totals,
        ),
        audiences=audiences,
        exposures=exposures,
        reach_by_actor=reach,
        last_selected_rounds=selected,
        last_action_rounds=acted,
        usage_total=usage,
        usage_round=usage.since(prior_usage),
    )


class MemoryDelivery(Value):
    written: int = Field(ge=0)
    skipped_duplicate: int = Field(ge=0)
    superseded: int = Field(ge=0)
    scored_calls: int = Field(ge=0)
    decisions: dict[str, int]


class BroadcastReceipt(Value):
    snapshot: RoundSnapshot
    memory_status: Literal["pending", "delivering", "complete"]
    memory_result: MemoryDelivery | None = None
    error_code: str | None = None
