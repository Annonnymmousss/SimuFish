"""Consolidation policy: which rows merge, which survives, and what compacts.

The survivor choice is the part worth testing hardest. A merge is irreversible
from retrieval's point of view — the absorbed rows stop being returned — so
picking the wrong survivor silently changes what the agent remembers, and picking
a later copy moves a fact forward in time.
"""

from __future__ import annotations

import uuid

import pytest
from app.memory.consolidation import (
    DEFAULT_COMPACTION_WINDOW,
    DUPLICATE_DISTANCE,
    MIN_COMPACTION_BATCH,
    Candidate,
    plan_compaction,
    plan_merges,
)


def candidate(
    *,
    round_number: int = 3,
    importance: int = 5,
    kind: str = "observation",
    text: str = "Beta cut its price.",
    events: tuple[str, ...] = ("ev_1",),
    identifier: uuid.UUID | None = None,
) -> Candidate:
    return Candidate(
        id=identifier or uuid.uuid4(),
        round=round_number,
        importance=importance,
        kind=kind,
        text=text,
        source_events=events,
    )


# ---------------------------------------------------------------- the merges


def test_two_near_duplicates_become_one_plan() -> None:
    first = candidate(importance=8, events=("ev_1",))
    second = candidate(importance=5, events=("ev_2",))

    [plan] = plan_merges([(first.id, second.id, 0.01)], [first, second])

    assert plan.survivor == first.id
    assert plan.duplicates == (second.id,)
    assert plan.saved == 1


def test_the_survivor_is_the_highest_importance_row() -> None:
    """Importance first because it is what retrieval ranks on, and the duplicates
    may well have been scored differently."""
    low = candidate(importance=3, round_number=2)
    high = candidate(importance=9, round_number=7)

    [plan] = plan_merges([(low.id, high.id, 0.02)], [low, high])

    assert plan.survivor == high.id


def test_the_earliest_row_breaks_an_importance_tie() -> None:
    """Keeping a later copy would move the fact forward in time, and the first
    record of something is the one whose round is historically right."""
    early = candidate(importance=6, round_number=2)
    late = candidate(importance=6, round_number=9)

    [plan] = plan_merges([(early.id, late.id, 0.02)], [early, late])

    assert plan.survivor == early.id


def test_the_survivor_inherits_every_source_event() -> None:
    """So a report tracing a finding back to events still reaches all of them,
    even though the absorbed rows have left retrieval."""
    first = candidate(importance=8, events=("ev_1", "ev_2"))
    second = candidate(importance=5, events=("ev_2", "ev_3"))

    [plan] = plan_merges([(first.id, second.id, 0.01)], [first, second])

    assert plan.source_events == ("ev_1", "ev_2", "ev_3")


def test_a_chain_of_near_duplicates_collapses_to_one_group() -> None:
    """Union-find, as Phase 4 used for entity resolution: A≈B and B≈C should
    become one memory even when A and C are a little further apart. At 0.05 a
    chain of three is the same sentence three times."""
    first = candidate(importance=9)
    second = candidate(importance=5)
    third = candidate(importance=4)

    plans = plan_merges(
        [(first.id, second.id, 0.02), (second.id, third.id, 0.03)],
        [first, second, third],
    )

    assert len(plans) == 1
    assert plans[0].survivor == first.id
    assert set(plans[0].duplicates) == {second.id, third.id}


def test_a_pair_above_the_threshold_is_not_merged() -> None:
    """A paraphrase sits around 0.10-0.15 and is deliberately left alone: two
    differently-worded memories can carry different detail, and merging them
    would silently pick one."""
    first, second = candidate(), candidate()

    assert plan_merges([(first.id, second.id, 0.12)], [first, second]) == []


def test_unrelated_groups_produce_separate_plans() -> None:
    a, b = candidate(importance=9), candidate(importance=4)
    c, d = candidate(importance=8), candidate(importance=3)

    plans = plan_merges([(a.id, b.id, 0.01), (c.id, d.id, 0.01)], [a, b, c, d])

    assert len(plans) == 2
    assert {plan.survivor for plan in plans} == {a.id, c.id}


def test_a_pair_naming_an_unknown_memory_is_ignored() -> None:
    """Rather than raising: the pairs come from a query and the candidates from
    another, and a row closed between the two is a race, not a bug."""
    known = candidate()

    assert plan_merges([(known.id, uuid.uuid4(), 0.01)], [known]) == []


def test_no_pairs_means_no_plans() -> None:
    assert plan_merges([], [candidate()]) == []


def test_the_threshold_is_the_roadmaps_similarity_expressed_as_distance() -> None:
    assert pytest.approx(1 - 0.95) == DUPLICATE_DISTANCE


# ------------------------------------------------------------ the compaction


def test_rounds_older_than_the_window_are_compacted() -> None:
    old = [candidate(round_number=index) for index in range(1, 6)]
    recent = [candidate(round_number=18)]

    plan = plan_compaction([*old, *recent], as_of_round=20, window=DEFAULT_COMPACTION_WINDOW)

    assert plan is not None
    assert plan.size == 5
    assert (plan.first_round, plan.last_round) == (1, 5)
    assert recent[0].id not in plan.memory_ids


def test_a_span_too_small_to_be_worth_a_model_call_is_skipped() -> None:
    """Summarising three rows into one costs a call to save two rows. `None`
    rather than an empty plan, because "nothing to do" and "produced nothing"
    are different outcomes a caller logs differently."""
    few = [candidate(round_number=index) for index in range(1, MIN_COMPACTION_BATCH)]

    assert plan_compaction(few, as_of_round=20) is None


def test_only_observations_are_compacted() -> None:
    """A reflection is already a compression, and summarising one would be a
    third-order statement with none of 7.1's depth accounting. A summary of
    summaries is the same problem."""
    observations = [candidate(round_number=index) for index in range(1, 6)]
    others = [
        candidate(round_number=2, kind="reflection"),
        candidate(round_number=2, kind="summary"),
        candidate(round_number=2, kind="belief"),
    ]

    plan = plan_compaction([*observations, *others], as_of_round=20)

    assert plan is not None
    assert plan.size == 5
    assert all(item.id not in plan.memory_ids for item in others)


def test_the_plan_keeps_every_source_event_in_the_span() -> None:
    memories = [candidate(round_number=index, events=(f"ev_{index}",)) for index in range(1, 6)]

    plan = plan_compaction(memories, as_of_round=20)

    assert plan is not None
    assert plan.source_events == tuple(f"ev_{index}" for index in range(1, 6))


def test_the_plan_is_ordered_so_it_is_reproducible() -> None:
    """The summary's dedupe key is derived from the memories it covers, so an
    unstable order would make a replayed compaction write a second summary of the
    same span."""
    memories = [candidate(round_number=index) for index in range(5, 0, -1)]

    first = plan_compaction(memories, as_of_round=20)
    again = plan_compaction(list(reversed(memories)), as_of_round=20)

    assert first is not None and again is not None
    assert first.memory_ids == again.memory_ids


def test_an_early_round_compacts_nothing() -> None:
    """At round 5 with a window of 8 there is nothing old enough, which is not a
    failure."""
    memories = [candidate(round_number=index) for index in range(1, 6)]

    assert plan_compaction(memories, as_of_round=5, window=8) is None
