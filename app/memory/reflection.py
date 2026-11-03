"""When to reflect, how deep, and what a reflection is allowed to cite.

Reflection is the step that turns a pile of observations into something an agent
can reason from: "Beta has cut its price three times in eight rounds" is not in
any single memory, and no amount of retrieval will produce it. Generative Agents
runs question → retrieve → synthesise → write back, and this module owns the
three decisions around that loop which are policy rather than prompting.

**When.** Every `R` rounds, *or* sooner if enough has happened. A fixed cadence
alone reflects on a quiet round and misses the round where everything changed; an
importance threshold alone can fire every round in a volatile market and never in
a calm one. Both, with whichever comes first, is the cheap way to get "regularly,
and also when it matters".

**How deep.** A reflection whose sources are reflections is a second-order
insight, and the roadmap caps that at 2. The reason is not tidiness: each level
is further from an event, and a chain of syntheses converges on confident
vagueness — "the market is competitive" — while costing a model call each time.
Depth is stored on the memory, so the cap is enforceable without walking the link
graph on every write.

**What it may cite.** Provenance has to stay intact: the report in Phase 12 cites
a finding, the finding cites a reflection, and the reflection has to cite the
observations that produced it or the chain ends in an assertion. So a reflection
links `derived_from` to **every** source, and a cycle guard refuses a source that
is the reflection itself or anything already derived from it — which a replayed
round can otherwise produce, because the same question retrieves the previous
answer.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from app.domain.memory import MAX_IMPORTANCE, Memory

#: Reflect at least this often, in rounds. Four is a guess with a reason: a
#: 20-round run then reflects five times, which is enough for an insight to be
#: retrievable in later rounds (7.1's own metric) and few enough that reflection
#: is not the dominant cost of a round.
DEFAULT_CADENCE_ROUNDS = 4
#: Or sooner, once this much importance has accumulated. Expressed in units of
#: `MAX_IMPORTANCE`, so "three maximally important things happened" rather than
#: a bare number that would change meaning if the scale did.
DEFAULT_IMPORTANCE_THRESHOLD = 3 * MAX_IMPORTANCE
#: A reflection on reflections is second-order. Deeper than that is further from
#: any event and converges on platitude.
MAX_DEPTH = 2
#: Where a memory's reflection depth lives. An observation has no entry and is
#: treated as depth 0.
DEPTH_KEY = "reflection_depth"


@dataclass(frozen=True)
class ReflectionTrigger:
    """Whether to reflect now, and which rule fired.

    The reason is carried because it is the difference between "the schedule came
    round" and "something big happened", and an operator reading the inspector
    wants to know which.
    """

    due: bool
    reason: str
    accumulated_importance: int = 0
    rounds_since: int = 0


def depth_of(memory: Memory) -> int:
    """How many reflection steps separate this memory from an event."""
    value = memory.provenance.get(DEPTH_KEY)
    return int(value) if isinstance(value, int | float | str) and str(value).isdigit() else 0


def depth_for(sources: Sequence[Memory]) -> int:
    """The depth a reflection over these sources would have."""
    return 1 + max((depth_of(source) for source in sources), default=0)


def eligible_sources(sources: Iterable[Memory]) -> list[Memory]:
    """Drop sources too deep to reflect on again.

    Filtering here rather than refusing the whole reflection: a batch of
    retrieved memories that happens to include one second-order reflection should
    still produce an insight from the rest, and refusing outright would make
    reflection stop working in exactly the late rounds it is most useful.
    """
    return [source for source in sources if depth_of(source) < MAX_DEPTH]


def should_reflect(
    *,
    round_number: int,
    last_reflection_round: int | None,
    importance_since: int,
    cadence: int = DEFAULT_CADENCE_ROUNDS,
    threshold: int = DEFAULT_IMPORTANCE_THRESHOLD,
) -> ReflectionTrigger:
    """Cadence or accumulated importance, whichever comes first.

    `last_reflection_round` of `None` means the agent has never reflected, which
    is not the same as having reflected in round 0: a run that starts at round 1
    should not reflect immediately, before there is anything to reflect on, so
    the cadence is measured from the first round either way.
    """
    since = round_number - (last_reflection_round if last_reflection_round is not None else 0)
    if importance_since >= threshold:
        return ReflectionTrigger(
            due=True,
            reason=f"importance {importance_since} reached the threshold of {threshold}",
            accumulated_importance=importance_since,
            rounds_since=since,
        )
    if since >= cadence:
        return ReflectionTrigger(
            due=True,
            reason=f"{since} rounds since the last reflection (cadence {cadence})",
            accumulated_importance=importance_since,
            rounds_since=since,
        )
    return ReflectionTrigger(
        due=False,
        reason=(f"{since} of {cadence} rounds and {importance_since} of {threshold} importance"),
        accumulated_importance=importance_since,
        rounds_since=since,
    )


def accumulated_importance(memories: Iterable[Memory], *, since_round: int) -> int:
    """Importance of everything recorded after `since_round`.

    Observations only. Counting a reflection's own importance towards the next
    reflection is a feedback loop: a high-importance insight would trigger the
    reflection that produces the next one, which is how an agent spends a whole
    run reflecting on its own reflections.
    """
    return sum(
        memory.importance
        for memory in memories
        if memory.round > since_round and memory.kind == "observation"
    )


def citable_sources(
    candidate_sources: Sequence[Memory],
    *,
    derived_from: Mapping[UUID, frozenset[UUID]] | None = None,
    writing: UUID | None = None,
) -> list[Memory]:
    """The sources a new reflection may legitimately cite.

    Two exclusions, both of which a replayed round can produce:

    * **Itself.** A reflection re-run with the same question retrieves its own
      previous answer, and a memory citing itself makes the provenance chain a
      loop that no reader can unwind.
    * **Anything derived from it.** The same mechanism one step removed, and the
      reason `derived_from` is passed in rather than inferred: the caller knows
      the link graph and this function must not need a database.
    """
    descendants = _descendants_of(writing, derived_from or {})
    return [
        source
        for source in candidate_sources
        if source.id != writing and source.id not in descendants
    ]


def _descendants_of(root: UUID | None, derived_from: Mapping[UUID, frozenset[UUID]]) -> set[UUID]:
    """Everything reachable from `root` through `derived_from`, root excluded."""
    if root is None:
        return set()
    # `derived_from` maps a memory to its sources, so the children of `root` are
    # the memories that list it as a source.
    children: dict[UUID, set[UUID]] = {}
    for memory_id, sources in derived_from.items():
        for source in sources:
            children.setdefault(source, set()).add(memory_id)

    found: set[UUID] = set()
    frontier = [root]
    while frontier:
        current = frontier.pop()
        for child in children.get(current, ()):  # pragma: no branch
            if child not in found:
                found.add(child)
                frontier.append(child)
    return found
