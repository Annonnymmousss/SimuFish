"""Decay: forgetting as a weight, and the floor that stops it becoming deletion.

The roadmap's pitfall is "decay so aggressive the agent develops amnesia at
round 10". The floor is what makes that impossible rather than merely unlikely —
a memory at zero decay can never be retrieved, so it can never be used again,
which is an absorbing state that amounts to deletion by arithmetic.
"""

from __future__ import annotations

import uuid

import pytest
from app.memory.decay import (
    ACCESS_BOOST,
    IDLE_LAMBDA,
    MAX_DECAY,
    MIN_DECAY,
    AccessLog,
    applied,
    decay_for,
    summarise,
)


def at(
    round_number: int, *, accesses: int = 0, last: int | None = None, recorded: int = 1
) -> float:
    return decay_for(
        access_count=accesses,
        last_accessed_round=last,
        recorded_round=recorded,
        as_of_round=round_number,
    )


# -------------------------------------------------------------- the curve


def test_a_fresh_memory_starts_undecayed() -> None:
    assert at(1, recorded=1) == pytest.approx(MAX_DECAY)


def test_an_unused_memory_loses_standing_over_a_run() -> None:
    path = [at(round_number) for round_number in (1, 5, 10, 15, 20)]

    assert path == sorted(path, reverse=True), f"decay should fall monotonically: {path}"
    assert path[-1] < 0.4, "by round 20 an untouched memory carries much less weight"


def test_being_retrieved_restores_standing() -> None:
    """The asymmetry that matters: use is evidence a memory is useful, and that
    evidence outweighs age."""
    untouched = at(20, recorded=1)
    used = at(20, accesses=3, last=18, recorded=1)

    assert used > untouched
    assert used > 0.8


def test_the_first_retrieval_counts_for_most() -> None:
    """Logarithmic in the count: the signal is "has this ever been useful", which
    one use establishes and twenty do not establish twenty times over.

    Measured with idle rounds in between, because the boost is a multiplier on a
    *decayed* base — a memory retrieved in the current round is at full strength
    whatever its count, so the count's shape is only observable once something
    has decayed for it to restore.
    """
    once = at(20, accesses=1, last=12)
    twice = at(20, accesses=2, last=12)
    twenty = at(20, accesses=20, last=12)

    assert twice > once, "a second use is worth something"
    assert twenty - twice < 10 * (twice - once), "but the curve flattens fast"


def test_a_memory_retrieved_this_round_is_at_full_strength() -> None:
    """Which is why the boost is invisible without idleness: nothing has decayed
    yet for it to restore."""
    assert at(10, accesses=1, last=10) == pytest.approx(MAX_DECAY)
    assert at(10, accesses=20, last=10) == pytest.approx(MAX_DECAY)


def test_decay_never_reaches_zero() -> None:
    """A memory at zero can never be retrieved and so can never recover — an
    absorbing state that is deletion by arithmetic, and this layer does not
    delete."""
    assert at(1_000) == pytest.approx(MIN_DECAY)
    assert at(1_000, accesses=0) >= MIN_DECAY


def test_decay_never_exceeds_one() -> None:
    """A heavily used memory is at full strength, not at extra strength: decay
    multiplies importance, and a multiplier above one would let use inflate a
    score past what the scorer assigned."""
    assert at(5, accesses=500, last=5) == pytest.approx(MAX_DECAY)


def test_a_never_retrieved_memory_is_idle_from_birth() -> None:
    """Measuring idleness from the recorded round for everything would reward a
    never-used memory for being recent; measuring from the last access only
    would leave it undecayed forever."""
    old_unused = at(20, recorded=1)
    new_unused = at(20, recorded=19)

    assert new_unused > old_unused
    assert old_unused < 0.4


def test_a_future_round_does_not_increase_decay() -> None:
    """Defensive: a negative idle count would read as a boost, which would make
    an as-of query at an earlier round see inflated weights."""
    assert at(1, recorded=5) == pytest.approx(MAX_DECAY)


def test_applied_scales_importance_and_nothing_else() -> None:
    assert applied(1.0, 0.5) == 0.5
    assert applied(0.6, 1.0) == pytest.approx(0.6)
    assert applied(1.0, 0.0) == MIN_DECAY, "the floor applies here too"


# ------------------------------------------------------------- the access log


def test_accesses_are_buffered_rather_than_written() -> None:
    """Reads must not wait on writes: eight memories per retrieval times sixteen
    agents is 128 round trips a round, every one inside the window an agent is
    waiting to think."""
    log = AccessLog()
    first, second = uuid.uuid4(), uuid.uuid4()

    log.record([first, second], round_number=4)

    assert log.size == 2
    assert log.pending() == {first: (1, 4), second: (1, 4)}


def test_the_same_memory_twice_in_one_round_is_one_access() -> None:
    """Retrieval frequency measures how many *rounds* a memory was useful in, and
    a round where a reflection and a turn both retrieved it is one such round."""
    log = AccessLog()
    memory_id = uuid.uuid4()

    log.record([memory_id], round_number=4)
    log.record([memory_id], round_number=4)

    assert log.pending() == {memory_id: (1, 4)}


def test_accesses_across_rounds_accumulate() -> None:
    log = AccessLog()
    memory_id = uuid.uuid4()

    log.record([memory_id], round_number=4)
    log.record([memory_id], round_number=7)

    assert log.pending() == {memory_id: (2, 7)}, "two rounds, latest is 7"


def test_clearing_empties_the_buffer() -> None:
    log = AccessLog()
    log.record([uuid.uuid4()], round_number=4)

    log.clear()

    assert log.size == 0 and log.pending() == {}


def test_an_empty_buffer_has_nothing_to_flush() -> None:
    assert AccessLog().pending() == {}


def test_summarise_describes_a_set_for_the_experiment_table() -> None:
    mean, low, high = summarise({uuid.uuid4(): 0.4, uuid.uuid4(): 0.8})

    assert (mean, low, high) == (pytest.approx(0.6), 0.4, 0.8)
    assert summarise({}) == (1.0, 1.0, 1.0)


def test_the_constants_are_the_ones_the_sql_is_given() -> None:
    """The decay formula exists twice — here and in SQL, where it is computed
    from the columns being updated so the stored value cannot disagree with the
    counts that produced it. These constants are what keep the two in step."""
    assert 0.0 < IDLE_LAMBDA < 1.0
    assert 0.0 < ACCESS_BOOST < 1.0
    assert 0.0 < MIN_DECAY < MAX_DECAY == 1.0
