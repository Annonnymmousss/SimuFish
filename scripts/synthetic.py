"""A synthetic memory corpus: 50k memories across 16 agents and 20 rounds.

Lives here rather than in a test because two different jobs need the same corpus
and must agree on its shape — the index benchmark (5.3) and the load-and-
correctness harness (5.5). A generator per caller would mean two definitions of
"realistic" and no way to compare their numbers.

**The vectors imitate measured embedding geometry, and that is the whole point.**
Random 384-dimensional unit vectors are almost all mutually orthogonal: every
pair sits at a cosine distance near 1.0, so the nearest neighbour is barely
nearer than the thousandth and an approximate index scores either perfectly or
randomly depending on tie-breaking. Real embeddings are not remotely like that.
Measured over 135 real sentences from this project's own corpus,
`bge-small-en-v1.5` puts **all pairs in a narrow band** — 1st percentile 0.304,
median 0.492, 99th 0.688 — with the nearest neighbour at 0.304 and the tenth at
0.387. The gap between a true match and an also-ran is about eight hundredths of
a cosine, which is precisely what makes approximate search a real question.

So the corpus is built in three parts to reproduce those three numbers: a shared
direction every vector leans on (which is why real pairs sit at 0.49 and not
1.0), a topic component drawn from a mixture of two centres (which gives a
continuum of near distances rather than two discrete bands), and noise. The
constants below were fitted to the measurement, and `make bench-index` prints
the corpus' own statistics next to the real ones so a drift is visible rather
than assumed.

The distribution of the other fields matters too, less dramatically:

* **Rows are spread over 16 agents**, because every real query is filtered to one
  of them and a filter that selects a sixteenth of the table is what makes
  approximate search hard. A benchmark on an unfiltered table measures something
  the application never does.
* **About a third of the rows are closed** (`valid_to` set), because revision is
  the normal case by round 20, and the partial index over open memories is only
  worth having if that fraction is substantial.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator, Sequence

import numpy as np
from app.domain.events import Event, Visibility

AGENTS = 16
ROUNDS = 20
DIMENSIONS = 384
#: Topic centres. Sixty-four gives a 50k corpus ~780 memories a topic — dense
#: enough that a nearest-neighbour search chooses between close candidates
#: instead of between one match and 49,999 strangers.
CLUSTERS = 64
#: Fitted to the measurement above. `SHARED` is the common component that makes
#: unrelated embeddings 0.49 apart rather than orthogonal; `TOPIC` is what makes
#: same-subject memories closer than that; `NOISE` is the rest.
SHARED = 0.713
TOPIC = 0.438
NOISE = 0.548
CLOSED_FRACTION = 0.3
#: One row in five hundred mentions a term no other row contains. Without this
#: every row of the corpus shares the same vocabulary, and a keyword search then
#: matches nearly everything — which measures ranking, not lookup, and so cannot
#: tell whether a GIN index earns its place. A selective term is the case the
#: index exists for.
RARE_TERM = "wombat"
RARE_EVERY = 500


def agent_ids(count: int = AGENTS) -> list[str]:
    roles = ("buyer", "seller", "regulator", "analyst")
    return [f"{roles[index % len(roles)]}_{index // len(roles) + 1}" for index in range(count)]


def unit_vectors(count: int, *, seed: int, dimensions: int = DIMENSIONS) -> np.ndarray:
    """`count` L2-normalised vectors whose distance distribution matches the
    measured one: a shared direction, a two-centre topic mixture, and noise."""
    rng = np.random.default_rng(seed)

    def normalised(matrix: np.ndarray) -> np.ndarray:
        return matrix / np.linalg.norm(matrix, axis=-1, keepdims=True)

    shared = normalised(rng.normal(size=dimensions))
    centres = normalised(rng.normal(size=(CLUSTERS, dimensions)))
    # Two centres per row rather than one, so near-distances form a continuum.
    # With a single centre every same-topic pair sits at exactly one distance,
    # and recall then measures tie-breaking rather than search quality.
    primary = centres[rng.integers(0, CLUSTERS, size=count)]
    secondary = centres[rng.integers(0, CLUSTERS, size=count)]
    weight = rng.uniform(0.5, 1.0, size=(count, 1))
    topic = normalised(weight * primary + (1.0 - weight) * secondary)
    noise = normalised(rng.normal(size=(count, dimensions)))
    # How strongly a row expresses its topic varies by row, which widens both
    # tails: some memories are far more distinctive than others, and a corpus
    # where every row is equally typical has no outliers for a search to miss.
    strength = rng.uniform(TOPIC * 0.5, TOPIC * 1.6, size=(count, 1))
    return normalised(SHARED * shared + strength * topic + NOISE * noise)


def literal(vector: np.ndarray) -> str:
    """pgvector's text form. Five decimals because the column is `halfvec`, which
    keeps about three — more digits would be bytes on the wire for nothing."""
    return "[" + ",".join(f"{value:.5f}" for value in vector) + "]"


def rows(
    count: int, run_id: uuid.UUID, *, seed: int = 7, model: str = "BAAI/bge-small-en-v1.5"
) -> Iterator[tuple[object, ...]]:
    """One tuple per memory, in the column order `insert_rows` expects."""
    vectors = unit_vectors(count, seed=seed)
    rng = np.random.default_rng(seed + 1)
    agents = agent_ids()
    closed = rng.random(count) < CLOSED_FRACTION
    for index in range(count):
        agent = agents[index % len(agents)]
        round_number = int(index // max(1, count // ROUNDS)) % ROUNDS
        text = (
            f"In round {round_number} I learned that Beta Payroll moved its seat price to "
            f"{900 + index % 300} INR, from event ev_{index}."
        )
        if index % RARE_EVERY == 0:
            text += f" Filed under {RARE_TERM}."
        key = hashlib.sha256(f"{agent}|{index}".encode()).hexdigest()[:48]
        yield (
            uuid.uuid4(),
            run_id,
            agent,
            "observation",
            text,
            literal(vectors[index]),
            model,
            1 + index % 10,
            round_number,
            round_number,
            # A closed memory ends a few rounds after it began, which is what
            # revision looks like: superseded while the run is still going.
            min(ROUNDS, round_number + 3) if closed[index] else None,
            key,
        )


# ------------------------------------------------------------------- as events

#: How a round's events divide by visibility. Chosen so the fan-out resembles a
#: real round rather than maximising rows: most of what happens in a market is
#: public, a fair amount is a decision nobody announces, and a little is a side
#: conversation. The mix matters because it decides how many memories an event
#: becomes — 16 for a public one against 1 for a private one — and therefore
#: what the write path is actually being asked to do.
PUBLIC_SHARE = 0.7
PRIVATE_SHARE = 0.2
#: Memories per event under that mix, for a 16-agent roster: 0.7*16 + 0.2*1 +
#: 0.1*2. Used to work backwards from a target corpus size to an event count.
MEMORIES_PER_EVENT = PUBLIC_SHARE * AGENTS + PRIVATE_SHARE + (1 - PUBLIC_SHARE - PRIVATE_SHARE) * 2

ARCHETYPES = ("smb_buyer", "incumbent", "regulator", "analyst")


def roster(count: int = AGENTS) -> dict[str, str]:
    """Agent id to archetype. Four archetypes over sixteen agents, which is what
    makes per-archetype importance scoring a 4x saving rather than a rounding
    error."""
    return {
        agent: ARCHETYPES[index % len(ARCHETYPES)] for index, agent in enumerate(agent_ids(count))
    }


def events_for_round(
    round_number: int, *, count: int, agents: Sequence[str], seed: int = 21
) -> list[Event]:
    """One round's events, deterministic in `(round_number, seed)`.

    Deterministic because the harness replays every round to check that doing so
    writes nothing twice — and a generator that produced different events the
    second time would make that check meaningless rather than failing it.
    """
    rng = np.random.default_rng(seed * 1_000 + round_number)
    events = []
    for index in range(count):
        actor = agents[int(rng.integers(0, len(agents)))]
        recipients: tuple[str, ...] = ()
        roll = float(rng.random())
        visibility: Visibility = "public"
        if PUBLIC_SHARE <= roll < PUBLIC_SHARE + PRIVATE_SHARE:
            visibility = "private"
        elif roll >= PUBLIC_SHARE + PRIVATE_SHARE:
            others = [agent for agent in agents if agent != actor]
            visibility = "dm"
            recipients = (others[int(rng.integers(0, len(others)))],)
        events.append(
            Event(
                # Derived from the round and its position, never random: the id is
                # what a replayed round has to reproduce.
                id=f"ev_{round_number}_{index}",
                round=round_number,
                actor_id=actor,
                visibility=visibility,
                recipients=recipients,
                summary=(
                    f"{actor} moved its seat price to {900 + (index * 7) % 400} INR "
                    f"in round {round_number}."
                ),
                payload={"price": 900 + (index * 7) % 400},
            )
        )
    return events
