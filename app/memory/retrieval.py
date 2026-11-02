"""Retrieval, starting from the version that is deliberately too simple.

Phase 6's whole method is "measure before improving", so this module begins with
`retrieve_v0` — cosine similarity, top k, nothing else — and the probe scores it
earns are the number every later subphase has to beat. Writing the baseline first
is not ceremony: without it, hybrid search and reranking would be justified by
the fact that they are known to work in general, which says nothing about whether
they work *here*, on this corpus, for these queries.

Two things are in place from the start rather than added later:

* **`as_of_round` is not optional in practice.** Every `RetrievalRequest` carries
  the round it is asked in, and the baseline honours it. Leaking a future round is
  the subtlest bug in this project — the agent's behaviour stays plausible, the
  simulation's results stop meaning anything — so the baseline must not leak
  either, or every improvement in the phase is measured against a cheat.

* **One request object, one result shape.** Each later retriever is an
  implementation of the same protocol, so 6.7's ablation can swap them without
  the harness knowing which is which. A retriever that needed a different call
  signature would be a retriever the ablation could not compare.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from app.domain.memory import Memory

#: How many memories a retrieval returns by default. Eight is the roadmap's
#: packing target: more than that does not fit a 900-token context alongside the
#: core memory block.
DEFAULT_LIMIT = 8
#: How many candidates a pipeline gathers before it narrows. Thirty, because
#: reranking the top five re-orders nothing — the roadmap lists that as a
#: pitfall, and it is one this constant exists to prevent.
DEFAULT_CANDIDATES = 30


@dataclass(frozen=True)
class RetrievalRequest:
    """What a retriever is asked. Deliberately explicit about time."""

    #: The text to retrieve against. In 6.5 this becomes a *built* query rather
    #: than the raw situation; for now it is whatever the caller has.
    query: str
    #: The round the agent is acting in. Nothing recorded after it may be seen.
    as_of_round: int
    limit: int = DEFAULT_LIMIT
    candidates: int = DEFAULT_CANDIDATES


@dataclass(frozen=True)
class Retrieved:
    """One memory and why it was chosen.

    `score` is comparable only within one retriever's results — a cosine
    similarity and an RRF score are different units, which is exactly the problem
    6.2 has to solve and the reason the ablation compares rankings rather than
    scores. `components` carries the parts that produced it, so the decision
    inspector can show a human why a memory surfaced instead of only that it did.
    """

    memory: Memory
    score: float
    components: dict[str, float] = field(default_factory=dict)


class Embedder(Protocol):
    @property
    def model(self) -> str: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class Searchable(Protocol):
    """The slice of the repository retrieval needs."""

    async def nearest(
        self, embedding: Sequence[float], *, limit: int = 10, as_of_round: int | None = None
    ) -> list[tuple[Memory, float]]: ...


class Retriever(Protocol):
    """What every version of retrieval in this phase looks like from outside."""

    @property
    def name(self) -> str: ...

    async def retrieve(self, request: RetrievalRequest) -> list[Retrieved]: ...


class CosineRetriever:
    """`retrieve_v0`: embed the query, take the nearest k, stop.

    No recency, no importance, no keyword matching, no diversity. It is here to
    be beaten, and to make the claim "hybrid retrieval is better" a measured one
    rather than a received one.

    What it is nonetheless expected to do well: anything a dense embedding is
    good at — paraphrase, synonymy, topical similarity. What it is expected to
    fail: exact identifiers, which have no useful position in embedding space,
    and any question whose answer depends on *when* something was said. Those two
    failures are what 6.2 and 6.3 are for, and the probe set contains both.
    """

    name = "cosine-only"

    def __init__(self, store: Searchable, embedder: Embedder) -> None:
        self._store = store
        self._embedder = embedder

    async def retrieve(self, request: RetrievalRequest) -> list[Retrieved]:
        [vector] = await self._embedder.embed([request.query])
        found = await self._store.nearest(
            vector, limit=request.limit, as_of_round=request.as_of_round
        )
        # Cosine *distance* comes back from pgvector; similarity is what reads
        # like a score, and 5.2 guarantees unit vectors so the conversion is
        # exact rather than approximate.
        return [
            Retrieved(
                memory=memory,
                score=1.0 - distance,
                components={"relevance": 1.0 - distance},
            )
            for memory, distance in found
        ]


def ids_of(results: Sequence[Retrieved]) -> list[UUID]:
    return [result.memory.id for result in results]
