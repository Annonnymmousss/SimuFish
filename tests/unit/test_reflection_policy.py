"""When to reflect, how deep, and what a reflection may cite.

All pure functions, so they can be exhausted rather than sampled — which matters
because the failure modes are a reflection loop that never fires, one that fires
every round, and a provenance chain with a cycle in it that no reader can unwind.
"""

from __future__ import annotations

import uuid

import pytest
from app.domain.memory import MAX_IMPORTANCE, Memory
from app.memory.reflection import (
    DEFAULT_CADENCE_ROUNDS,
    DEFAULT_IMPORTANCE_THRESHOLD,
    DEPTH_KEY,
    MAX_DEPTH,
    accumulated_importance,
    citable_sources,
    depth_for,
    depth_of,
    eligible_sources,
    should_reflect,
)

RUN = uuid.uuid4()


def memory(
    *,
    round_number: int = 3,
    importance: int = 5,
    kind: str = "observation",
    depth: int | None = None,
    identifier: uuid.UUID | None = None,
) -> Memory:
    provenance: dict[str, object] = {} if depth is None else {DEPTH_KEY: depth}
    return Memory(
        id=identifier or uuid.uuid4(),
        run_id=RUN,
        agent_id="buyer_1",
        kind=kind,
        text=f"something from round {round_number}",
        importance=importance,
        round=round_number,
        provenance=provenance,
        valid_from=round_number,
        dedupe_key=f"key-{uuid.uuid4().hex[:8]}",
    )


# ------------------------------------------------------------------ the trigger


def test_the_cadence_fires_on_a_quiet_run() -> None:
    """A fixed schedule is what stops an agent never reflecting in a calm market."""
    trigger = should_reflect(
        round_number=DEFAULT_CADENCE_ROUNDS, last_reflection_round=0, importance_since=1
    )

    assert trigger.due
    assert "rounds since" in trigger.reason


def test_accumulated_importance_fires_early_on_a_volatile_one() -> None:
    trigger = should_reflect(
        round_number=1, last_reflection_round=0, importance_since=DEFAULT_IMPORTANCE_THRESHOLD
    )

    assert trigger.due
    assert "importance" in trigger.reason


def test_neither_rule_met_means_no_reflection() -> None:
    trigger = should_reflect(round_number=2, last_reflection_round=0, importance_since=5)

    assert not trigger.due
    assert "of 4 rounds" in trigger.reason, "and the reason says how close it was"


def test_importance_wins_when_both_would_fire() -> None:
    """Reported as the importance rule because that is the more informative
    answer: an operator wants to know something big happened."""
    trigger = should_reflect(
        round_number=9,
        last_reflection_round=0,
        importance_since=DEFAULT_IMPORTANCE_THRESHOLD + 1,
    )

    assert trigger.due
    assert "importance" in trigger.reason


def test_an_agent_that_has_never_reflected_still_waits_for_the_cadence() -> None:
    """`None` is not the same as "reflected in round 0", but it must not mean
    "reflect immediately" either — there is nothing to reflect on in round 1."""
    assert not should_reflect(round_number=1, last_reflection_round=None, importance_since=0).due
    assert should_reflect(
        round_number=DEFAULT_CADENCE_ROUNDS, last_reflection_round=None, importance_since=0
    ).due


def test_the_threshold_is_expressed_in_units_of_the_importance_scale() -> None:
    """So it keeps meaning "three maximally important things happened" if the
    scale ever changes."""
    assert DEFAULT_IMPORTANCE_THRESHOLD == 3 * MAX_IMPORTANCE


def test_only_observations_count_towards_the_next_reflection() -> None:
    """Counting a reflection's own importance is a feedback loop: a high-scoring
    insight would trigger the reflection that produces the next one."""
    memories = [
        memory(round_number=5, importance=9),
        memory(round_number=6, importance=10, kind="reflection"),
        memory(round_number=2, importance=10),
    ]

    assert accumulated_importance(memories, since_round=4) == 9


# -------------------------------------------------------------------- the depth


def test_an_observation_is_depth_zero() -> None:
    assert depth_of(memory()) == 0


def test_a_reflection_over_observations_is_first_order() -> None:
    assert depth_for([memory(), memory()]) == 1


def test_a_reflection_over_reflections_is_second_order() -> None:
    assert depth_for([memory(depth=1), memory()]) == 2


def test_sources_too_deep_to_reflect_on_again_are_dropped() -> None:
    """Filtered rather than refusing the whole reflection: a retrieved batch that
    happens to include a second-order insight should still produce something from
    the rest, or reflection stops working in the late rounds it is most useful."""
    shallow, deep = memory(depth=1), memory(depth=MAX_DEPTH)

    kept = eligible_sources([shallow, deep])

    assert kept == [shallow]


def test_a_malformed_depth_reads_as_zero_rather_than_raising() -> None:
    """Provenance is a free-form dict; a reflection loop must not die because
    something wrote a string there."""
    odd = memory()
    assert depth_of(odd.model_copy(update={"provenance": {DEPTH_KEY: "nonsense"}})) == 0


# ---------------------------------------------------------------- the citations


def test_a_reflection_cannot_cite_itself() -> None:
    """Which a replayed round produces: the same question retrieves the previous
    answer, and a memory citing itself makes the chain a loop."""
    itself = memory(kind="reflection", depth=1)
    other = memory()

    kept = citable_sources([itself, other], writing=itself.id)

    assert kept == [other]


def test_a_reflection_cannot_cite_anything_derived_from_it() -> None:
    """The same mechanism one step removed."""
    root = memory(kind="reflection", depth=1)
    child = memory(kind="reflection", depth=2)
    grandchild = memory(kind="reflection", depth=2)
    unrelated = memory()
    derived_from = {
        child.id: frozenset({root.id}),
        grandchild.id: frozenset({child.id}),
    }

    kept = citable_sources(
        [child, grandchild, unrelated], derived_from=derived_from, writing=root.id
    )

    assert kept == [unrelated]


def test_without_a_link_graph_everything_but_itself_is_citable() -> None:
    first, second = memory(), memory()

    assert citable_sources([first, second]) == [first, second]


def test_a_cycle_in_the_link_graph_does_not_hang_the_guard() -> None:
    """Links should never form a cycle; a guard that loops forever on one would
    be worse than the cycle."""
    first, second = memory(kind="reflection"), memory(kind="reflection")
    derived_from = {first.id: frozenset({second.id}), second.id: frozenset({first.id})}

    kept = citable_sources([first, second], derived_from=derived_from, writing=first.id)

    assert kept == []


@pytest.mark.parametrize("rounds", [1, 2, 3, 4, 8, 20])
def test_the_trigger_never_claims_a_negative_gap(rounds: int) -> None:
    trigger = should_reflect(round_number=rounds, last_reflection_round=rounds, importance_since=0)

    assert trigger.rounds_since == 0
    assert not trigger.due
