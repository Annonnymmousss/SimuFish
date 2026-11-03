"""Forgetting as a weight, never as a delete.

An agent that keeps every memory at full strength for twenty rounds retrieves
worse by the end than one that forgets, because the store fills with things that
were scored important once and have not mattered since — a vendor newsletter
rated 4, a call rescheduled, a price from eight rounds ago that nothing has
referred to. Decay is how a memory's standing falls when nothing uses it.

**What decay multiplies, and why that is the only honest place for it.** PRD
§7.3's score has no decay term, and adding a sixth weight would mean re-tuning
the five that 6.3 already measured. So decay scales the **importance** term
instead: importance is the claim "this mattered to this actor", and a memory
nobody has retrieved in ten rounds has had that claim quietly disconfirmed. The
relevance and recency terms are untouched, because how well a memory matches a
query and when it was recorded are facts about it that use cannot change.

**Two signals, pulling against each other.** Idle rounds push decay down;
retrievals push it back up. A memory retrieved often stays strong even when old,
which is what makes the board's price ceiling survive to round 15 while the
newsletter from round 9 does not. The asymmetry is deliberate: being used is
evidence that a memory is useful, and that evidence is worth more than age.

**There is a floor.** Decay bottoms out rather than reaching zero, because a
memory at zero can never be retrieved and therefore can never be used again —
an absorbing state that amounts to deletion by arithmetic. The roadmap's pitfall
is "decay so aggressive the agent develops amnesia at round 10"; a floor is what
makes that impossible rather than unlikely.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from uuid import UUID

#: How fast an unused memory loses standing, per idle round. 0.06 gives a
#: half-life of about 11 rounds — long enough that a 20-round run does not
#: amputate its own first half, short enough that by the end an untouched memory
#: carries roughly half the weight of one in regular use.
IDLE_LAMBDA = 0.06
#: How much each retrieval restores. Logarithmic in the count, so the first
#: retrieval matters most and the twentieth barely moves it: the signal being
#: measured is "has this ever been useful", which one use establishes and twenty
#: do not establish twenty times over.
ACCESS_BOOST = 0.22
#: The floor. A memory at zero can never be retrieved and so can never be used
#: again, which is deletion by arithmetic — and this layer does not delete.
MIN_DECAY = 0.15
MAX_DECAY = 1.0


def decay_for(
    *,
    access_count: int,
    last_accessed_round: int | None,
    recorded_round: int,
    as_of_round: int,
) -> float:
    """The multiplier for a memory, given how it has been used.

    Idle rounds are counted from the **last access if there was one, otherwise
    from when the memory was recorded** — a memory that has never been retrieved
    is idle from birth, which is the case decay exists to penalise. Measuring
    from the recorded round for everything would reward a never-used memory for
    being recent, and measuring from the last access only would leave
    never-accessed memories undecayed forever.
    """
    since = as_of_round - (
        last_accessed_round if last_accessed_round is not None else recorded_round
    )
    idle = max(0, since)
    used = math.log1p(max(0, access_count))
    value = math.exp(-IDLE_LAMBDA * idle) * (1.0 + ACCESS_BOOST * used)
    return max(MIN_DECAY, min(MAX_DECAY, value))


@dataclass
class AccessLog:
    """Retrievals buffered for one batched write.

    **Reads must not wait on a write.** Retrieval happens once per agent per
    round and is on the critical path of a turn; an `UPDATE` per returned memory
    would be eight writes per retrieval and 128 per round, each one a round trip
    inside the window an agent is waiting to think. So accesses are collected
    here and flushed once — by the round's own fan-in, which already exists for
    exactly this kind of cross-agent bookkeeping (3.6).

    The cost of buffering is that a crash loses a round's access statistics. That
    is the right thing to lose: decay is a ranking heuristic, and a round of
    missing counts shifts a weight slightly, where a round of missing *memories*
    would change what an agent knows. Nothing reads access counts for
    correctness.

    Counts are per `(memory, round)`, so an agent retrieving the same memory
    twice in one round registers one access. Retrieval frequency is meant to
    measure "how many rounds has this been useful in", and a round in which a
    reflection and a turn both retrieved the same memory is one such round.
    """

    #: `memory id -> the rounds it was retrieved in`.
    seen: dict[UUID, set[int]] = field(default_factory=dict)

    def record(self, memory_ids: Sequence[UUID], *, round_number: int) -> None:
        for memory_id in memory_ids:
            self.seen.setdefault(memory_id, set()).add(round_number)

    def pending(self) -> dict[UUID, tuple[int, int]]:
        """Per memory: how many rounds it was used in, and the latest."""
        return {
            memory_id: (len(rounds), max(rounds))
            for memory_id, rounds in self.seen.items()
            if rounds
        }

    def clear(self) -> None:
        self.seen.clear()

    @property
    def size(self) -> int:
        return len(self.seen)


def applied(importance: float, decay: float) -> float:
    """The importance term after decay. Separated so the ablation can skip it."""
    return importance * max(MIN_DECAY, min(MAX_DECAY, decay))


def summarise(decays: Mapping[UUID, float]) -> tuple[float, float, float]:
    """Mean, minimum and maximum decay across a set, for the experiment's table."""
    if not decays:
        return 1.0, 1.0, 1.0
    values = list(decays.values())
    return sum(values) / len(values), min(values), max(values)
