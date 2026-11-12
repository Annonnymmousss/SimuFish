"""Simulation state, and the reducers that make it safe to replay.

Node signatures are constrained by LangGraph: its node protocol is
`__call__(self, state: StateT)`, so a node's first parameter has to be *named*
`state` — naming it anything else silently fails type checking rather than
failing at runtime.

LangGraph checkpoints state after every node and *replays* nodes after a crash or
when a run is forked. That makes two properties non-negotiable:

* **Writes must be idempotent.** A node that appends an event and then runs again
  must not append it twice, so the event channel deduplicates by id rather than
  blindly concatenating. The round counter only moves forward for the same reason.
  Event ids are therefore *derived* from the run, round and actor, never generated:
  a random id would make a replayed round a second round's worth of history.
* **Several nodes write at once.** A round fans out one branch per agent, and every
  branch writes to the same channels in the same super-step. A channel without a
  reducer refuses that outright, and a channel with the wrong reducer accepts it
  and quietly loses data — which is the more expensive mistake, and the reason
  `pending_actions` is keyed and `tokens_spent` is reconciled rather than summed.
* **State must stay small.** Every byte here is written to Postgres on every node.
  So state holds *references* — event ids, agent ids, metric numbers — while the
  bodies (event payloads, memories, reports) live in their own tables. A test
  enforces a size budget, because this is the kind of thing that degrades slowly.

Run configuration is also kept in state, under a write-once channel: an A/B
comparison is only meaningful if the seed, model and prompt versions cannot drift
mid-run (PRD 11.1).
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal, NotRequired, TypedDict

#: Lifecycle of a run, as the graph sees it.
RunStatus = Literal["pending", "running", "paused", "halted", "completed", "failed"]
#: Why a run stopped, so a partial run is still interpretable (PRD 10.5).
HaltReason = Literal["max_rounds", "converged", "budget_exhausted", "error_budget", "cancelled"]


class RunConfig(TypedDict):
    """Everything that must not change once a run starts.

    This is the provenance an A/B comparison rests on: two runs are comparable
    only if they differ in the declared intervention and nothing else.
    """

    run_id: str
    world_id: str
    seed: int
    max_rounds: int
    #: The roster, which decides the width of every round's fan-out. Here rather
    #: than derived from the world each round because a comparison in which one
    #: side had an extra agent would not be a comparison.
    agents: list[str]
    #: Model and prompt versions, resolved at start, so a mid-run deploy cannot
    #: silently change what is being compared.
    models: dict[str, str]
    prompt_versions: dict[str, str]
    #: The one thing being varied, e.g. {"price": 999}. Empty for a baseline.
    intervention: dict[str, Any]
    retrieval_weights: dict[str, float]
    #: Opt-in continual memory. Omitted on older checkpoints means a clean reset.
    #: Part of the immutable config: changing it mid-run invalidates comparisons.
    carry_memory: NotRequired[bool]


class EventRef(TypedDict):
    """A pointer to an event, not the event.

    The payload lives in the `events` table; what the graph needs in order to
    schedule, filter and halt is this much.
    """

    id: str
    round: int
    actor_id: str
    type: str
    visibility: Literal["public", "private", "dm"]


class PendingAction(TypedDict):
    """An action an agent chose this round, before the referee has resolved it.

    `round` is part of the action rather than implied by the channel it sits in,
    because the channel is written by every branch of a fan-out at once: the
    round is what makes one action distinguishable from the same agent's action
    in the round before.
    """

    agent_id: str
    round: int
    name: str
    args: dict[str, Any]
    #: Memory ids the agent cited, kept for the decision inspector.
    cites: list[str]


# --------------------------------------------------------------------- reducers


def write_once[T](current: T | None, incoming: T | None) -> T | None:
    """Accept the first value, then refuse to change.

    A replayed node writing the same config is fine; a node writing a *different*
    seed or model mid-run would quietly invalidate every comparison, so it raises
    rather than winning.
    """
    if current is None:
        return incoming
    if incoming is None or incoming == current:
        return current
    raise ValueError("run configuration is immutable once a run has started")


def append_unique(
    current: list[EventRef] | None, incoming: list[EventRef] | None
) -> list[EventRef]:
    """Append events, ignoring ids already present.

    Append-only is what makes the feed an audit trail; deduplication by id is what
    makes a replayed round produce the same feed as the original one.
    """
    merged = list(current or [])
    seen = {event["id"] for event in merged}
    for event in incoming or []:
        if event["id"] not in seen:
            seen.add(event["id"])
            merged.append(event)
    return merged


def append_actions(
    current: list[PendingAction] | None, incoming: list[PendingAction] | None
) -> list[PendingAction]:
    """Collect one action per agent per round, first write winning.

    This channel is the reason fan-out needs reducers at all. Sixteen agent
    branches run in the same super-step and each writes the action it chose; a
    replace-on-write channel would raise, and last-write-wins would keep whichever
    branch the event loop happened to finish last. Keyed on `(round, agent_id)`,
    the merge is order-independent — and a replayed branch, which may well get a
    *different* answer from the model, cannot overwrite the decision the run
    already recorded.
    """
    merged = list(current or [])
    seen = {(action["round"], action["agent_id"]) for action in merged}
    for action in incoming or []:
        key = (action["round"], action["agent_id"])
        if key not in seen:
            seen.add(key)
            merged.append(action)
    return merged


def merge_metrics(
    current: dict[str, float] | None, incoming: dict[str, float] | None
) -> dict[str, float]:
    """Per-key last-write-wins: each round recomputes the metrics it owns."""
    return {**(current or {}), **(incoming or {})}


def monotonic_max(current: int | None, incoming: int | None) -> int:
    """Never moves backwards, so a replayed node cannot rewind the run."""
    return max(current or 0, incoming or 0)


class SimState(TypedDict):
    """What LangGraph persists between nodes.

    Mutable channels carry their reducer in the annotation; everything without one
    is replace-on-write, which is correct for values a single node owns outright.
    """

    config: Annotated[RunConfig | None, write_once]
    #: Append-only, deduplicated by id.
    events: Annotated[list[EventRef], append_unique]
    #: Per-key merge, recomputed by the referee each round.
    metrics: Annotated[dict[str, float], merge_metrics]
    #: Forward-only.
    round: Annotated[int, monotonic_max]
    #: Billable tokens **as reconciled from the ledger**, forward-only. Deliberately
    #: not a sum of per-branch deltas: `monotonic_max` over sixteen branches each
    #: reporting what it spent would record the largest single turn and call it the
    #: round's cost. The ledger is the source of truth, so one node per round reads
    #: the total back from it — which is the fan-in node, and is why there is one.
    tokens_spent: Annotated[int, monotonic_max]
    #: One action per agent per round, written by every branch of the fan-out.
    pending_actions: Annotated[list[PendingAction], append_actions]

    # Replace-on-write: each is owned by exactly one node per round.
    status: RunStatus
    active_agents: list[str]
    halt_reason: NotRequired[HaltReason | None]
    error: NotRequired[str | None]


class StateUpdate(TypedDict, total=False):
    """What a node returns: only the channels it owns.

    Every key is optional, which is the single-responsibility rule expressed as a
    type — a node that wants to write six channels is six nodes. LangGraph merges
    the update through the reducers above.
    """

    config: RunConfig
    events: list[EventRef]
    metrics: dict[str, float]
    round: int
    tokens_spent: int
    status: RunStatus
    active_agents: list[str]
    pending_actions: list[PendingAction]
    halt_reason: HaltReason | None
    error: str | None


def initial_state(config: RunConfig) -> SimState:
    """A run before its first round."""
    return SimState(
        config=config,
        events=[],
        metrics={},
        round=0,
        tokens_spent=0,
        status="pending",
        active_agents=[],
        pending_actions=[],
        halt_reason=None,
        error=None,
    )


def state_size_bytes(state: SimState) -> int:
    """Serialised size, as a stand-in for what a checkpoint writes.

    Used by the size-budget test: state that grows with event *content* rather
    than event *count* is the failure this guards against.
    """
    return len(json.dumps(state, default=str).encode())
