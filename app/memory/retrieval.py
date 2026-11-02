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

from app.domain.memory import FusedHit, Memory

#: How many memories a retrieval returns by default. Eight is the roadmap's
#: packing target: more than that does not fit a 900-token context alongside the
#: core memory block.
DEFAULT_LIMIT = 8
#: How many candidates a pipeline gathers before it narrows. Thirty, because
#: reranking the top five re-orders nothing — the roadmap lists that as a
#: pitfall, and it is one this constant exists to prevent.
DEFAULT_CANDIDATES = 30
#: The constant in `1/(k + rank)`. Sixty is the value from the original RRF
#: paper and the one every implementation uses; it is large enough that rank 1
#: does not swamp rank 5, and small enough that rank 1 still clearly beats rank
#: 20. Exposed because 6.7 should be able to show it was not quietly tuned.
RRF_K = 60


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


class Fusable(Protocol):
    """A store that can run both halves of a hybrid search in one statement."""

    async def hybrid(
        self,
        embedding: Sequence[float],
        keywords: str,
        *,
        as_of_round: int,
        limit: int = 30,
        candidates: int = 30,
        rrf_k: int = 60,
    ) -> list[FusedHit]: ...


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


def keyword_query(query: str) -> str:
    """Turn prose into a `websearch_to_tsquery` disjunction.

    This exists because of a default that silently produces nothing useful:
    `websearch_to_tsquery` and `plainto_tsquery` both **AND** their terms, so
    "What is Beta Payroll charging per seat now?" becomes
    `beta & payrol & charg & per & seat` and matches no memory at all. Keyword
    search over a question needs OR, and the loss is real — a memory matching one
    term out of five still scores, which is noisy — but RRF only reads the
    *ordering* of the keyword half, and `ts_rank` already ranks a memory matching
    four terms above one matching one.

    Done here rather than in SQL because the alternative is lexing the query with
    `to_tsvector` and re-joining the lexemes with `|`, which loses phrase
    structure and errors on an empty result. Postgres treats `OR` as a keyword in
    `websearch_to_tsquery`, so the join is enough, and an empty query yields an
    empty tsquery that matches nothing rather than raising.

    Punctuation is left alone: `websearch_to_tsquery` is designed for untrusted
    input, and stripping it here would break the one case keyword search is
    unambiguously good at — `PR-4410` lexes to the phrase `'pr' <-> '-4410'`,
    which matches that invoice and not `PR-4409`.
    """
    terms = [term for term in query.split() if term not in {"OR", "AND", "-"}]
    return " OR ".join(terms)


class HybridRetriever:
    """Dense and keyword search fused by reciprocal rank, in one statement.

    What this is expected to add over `cosine-only`, and what it is not. It
    should help where a query names something exactly — a code, a number, a
    proper noun — that the dense half ranks middling, and where a question's
    wording and a memory's wording share words but not shape. It cannot help
    where the right answer depends on *when* a thing was said, or how much it
    mattered, or who said it: both halves rank on the text alone. 6.1's baseline
    measured those to be this corpus' real weaknesses, so the honest expectation
    here is a modest gain, and 6.7's table is where that gets settled.
    """

    name = "hybrid-rrf"

    def __init__(self, store: Fusable, embedder: Embedder, *, rrf_k: int = RRF_K) -> None:
        self._store = store
        self._embedder = embedder
        self._rrf_k = rrf_k

    async def retrieve(self, request: RetrievalRequest) -> list[Retrieved]:
        [vector] = await self._embedder.embed([request.query])
        hits = await self._store.hybrid(
            vector,
            keyword_query(request.query),
            as_of_round=request.as_of_round,
            limit=request.limit,
            candidates=request.candidates,
            rrf_k=self._rrf_k,
        )
        return [
            Retrieved(
                memory=hit.memory,
                score=hit.score,
                # Kept apart rather than summed into one number: an RRF score of
                # 0.032 cannot tell anyone whether a memory arrived because it
                # reads like the query or because it contains a word from it.
                components={
                    "rrf": hit.score,
                    "vector_rank": float(hit.vector_rank) if hit.vector_rank else 0.0,
                    "keyword_rank": float(hit.keyword_rank) if hit.keyword_rank else 0.0,
                },
            )
            for hit in hits
        ]
