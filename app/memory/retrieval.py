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

from app.core.logging import get_logger
from app.domain.memory import FusedHit, Memory
from app.memory.rerank import Reranker, confidence
from app.memory.scoring import (
    RECENCY_LAMBDA,
    AffinitySource,
    Candidate,
    ProvenanceAffinity,
    RetrievalWeights,
    select_mmr,
    term_scores,
)

_log = get_logger("app.memory.retrieval")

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

    #: The text the dense half retrieves against.
    query: str
    #: The round the agent is acting in. Nothing recorded after it may be seen.
    as_of_round: int
    limit: int = DEFAULT_LIMIT
    candidates: int = DEFAULT_CANDIDATES
    #: What the keyword half searches for, as a `websearch_to_tsquery`
    #: expression. `None` means "derive it from the query", which is 6.2's
    #: behaviour and dilutes on common words; 6.5's query construction passes a
    #: handful of salient terms instead, and an empty string means "dense only".
    #: Separate from `query` because the two halves want different things: an
    #: embedding wants prose, a tsquery wants discriminating tokens.
    keywords: str | None = None
    #: Additional dense queries, retrieved separately and fused by rank. Used by
    #: the multi-query strategy; concatenating two questions instead would give
    #: one embedding sitting between them that matches neither.
    extra_queries: tuple[str, ...] = ()
    #: What the agent actually wants to know, if `query` is not that.
    #:
    #: These come apart under HyDE, where `query` is a model-invented answer that
    #: exists only to sit near real memories in embedding space. A cross-encoder
    #: given that text scores candidates against a fabrication: measured, it took
    #: nDCG from 0.777 to 0.591. Any stage that *reads* the query rather than
    #: embedding it should use this.
    question: str | None = None

    @property
    def asked(self) -> str:
        return self.question or self.query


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
            request.keywords if request.keywords is not None else keyword_query(request.query),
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


class CompositeRetriever:
    """PRD §7.3: candidates from one source, then scored on five terms and
    selected for diversity.

    **Candidate gathering is injected.** The same scoring runs over cosine
    candidates or over hybrid ones, which is what makes 6.7's table a matrix
    rather than a pile of bespoke retrievers: `+recency`, `+importance` and
    `+social` are this class with different weights, and `hybrid+MMR` is this
    class with a different candidate source.

    **Candidates are gathered wide and returned narrow.** Thirty in, eight out.
    Scoring the top eight would leave nothing for recency or importance to
    promote — the memory that should win may be twentieth on similarity alone,
    which is precisely the case `p02` describes.

    **Re-embedding the candidates is how redundancy gets vectors.** 5.2's cache
    is keyed by content hash, so the second round onwards this is one batched
    lookup, and the vectors match the stored ones because the model is the same.
    If the embedder is unavailable the redundancy term falls back to token
    overlap alone, which degrades diversity rather than retrieval.
    """

    def __init__(
        self,
        candidates: Retriever,
        embedder: Embedder,
        *,
        viewer: str,
        weights: RetrievalWeights | None = None,
        affinity: AffinitySource | None = None,
        # Configurable so the calibration can be *tested* rather than asserted in
        # a docstring, and so Phase 9 can vary how fast a given agent forgets.
        lam: float = RECENCY_LAMBDA,
        #: Off is the ablation row for 7.6: "disable decay and show the
        #: degradation in retrieval precision over 20 rounds".
        use_decay: bool = True,
        name: str | None = None,
    ) -> None:
        self._candidates = candidates
        self._embedder = embedder
        self._viewer = viewer
        self._weights = weights or RetrievalWeights()
        self._affinity = affinity or ProvenanceAffinity()
        self._lam = lam
        self._use_decay = use_decay
        self._name = name or f"composite({candidates.name})"

    @property
    def name(self) -> str:
        return self._name

    @property
    def weights(self) -> RetrievalWeights:
        return self._weights

    async def retrieve(self, request: RetrievalRequest) -> list[Retrieved]:
        wide = await self._candidates.retrieve(
            RetrievalRequest(
                query=request.query,
                as_of_round=request.as_of_round,
                limit=request.candidates,
                candidates=request.candidates,
                keywords=request.keywords,
                extra_queries=request.extra_queries,
                question=request.asked,
            )
        )
        if not wide:
            return []

        vectors = await self._vectors([result.memory.text for result in wide])
        scaled = self._relevance_scale(wide)
        candidates = [
            Candidate(
                memory=result.memory,
                relevance=scaled[index],
                vector=vectors[index] if vectors else None,
            )
            for index, result in enumerate(wide)
        ]
        components = {}
        for index, candidate in enumerate(candidates):
            parts = term_scores(
                candidate,
                viewer=self._viewer,
                as_of_round=request.as_of_round,
                affinity=self._affinity,
                lam=self._lam,
                use_decay=self._use_decay,
            )
            # The source's own number, kept for the inspector: a scaled
            # relevance of 1.0 says "best of this candidate set", which is not
            # the same claim as a cosine similarity of 0.81.
            parts["source_score"] = wide[index].score
            components[str(candidate.memory.id)] = parts
        selected = select_mmr(candidates, components, self._weights, limit=request.limit)
        return [
            Retrieved(memory=candidate.memory, score=score, components=parts)
            for candidate, score, parts in selected
        ]

    @staticmethod
    def _relevance_scale(results: Sequence[Retrieved]) -> list[float]:
        """Rescale the candidate source's scores to span [0, 1].

        **This is the difference between the weights meaning what they say and
        not.** Measured on this corpus: raw cosine similarity spans only 0.330
        across 30 candidates, because real embeddings sit in the narrow shell
        5.3 measured — unrelated sentences at 0.49 cosine distance, nearest
        neighbours at 0.30. So a relevance term weighted 0.35 discriminates over
        0.35 x 0.330 = 0.116, while recency weighted 0.20 discriminates over its
        full 0.200 and importance over 0.180. The term with the largest nominal
        weight was the weakest in effect, and the first measurement of composite
        scoring came out *below* the cosine baseline because of it: 0.685 nDCG
        down to 0.584.

        Rescaling costs something real and worth stating: the term becomes
        relative to the candidate set, so a query with no good answer still has a
        candidate scoring 1.0. That is the abstention problem `p14` describes,
        and it was already unsolved — top-k returns k regardless. It is not made
        worse by fixing the weights.

        A degenerate set (one candidate, or all tied) scales to 1.0 rather than
        to 0: the candidates are the best available, and scoring them all zero
        would hand the ranking entirely to the other terms.
        """
        scores = [result.score for result in results]
        if not scores:
            return []
        low, high = min(scores), max(scores)
        if high - low < 1e-9:
            return [1.0] * len(scores)
        return [(score - low) / (high - low) for score in scores]

    async def _vectors(self, texts: Sequence[str]) -> list[list[float]]:
        try:
            return await self._embedder.embed(texts)
        except Exception:
            # Diversity degrades to token overlap; retrieval still works.
            return []


class RerankingRetriever:
    """Take a wide shortlist from another retriever, reorder it with a cross-encoder.

    **Wide in, narrow out — thirty to eight.** The roadmap lists reranking the
    top five as a pitfall and it is the right warning: a cross-encoder can only
    reorder what it is given, so handing it the five a cheap scorer already liked
    forfeits the whole point. The memory that should win may be twentieth on
    similarity, and a cross-encoder is the only stage that can tell.

    **A separate class rather than a flag.** 6.7 has to measure reranking's
    contribution, and a configuration that is a different object is one the
    ablation can construct explicitly. A boolean threaded through the pipeline
    would make "with and without" a property of state rather than of the thing
    under test.

    **It degrades to the order it was given.** If the model cannot be loaded, or
    returns the wrong number of scores, the shortlist is truncated and passed
    through. A reranker improves a ranking that already works, so it must not be
    able to make retrieval fail.
    """

    def __init__(
        self,
        candidates: Retriever,
        reranker: Reranker,
        *,
        name: str | None = None,
    ) -> None:
        self._candidates = candidates
        self._reranker = reranker
        self._name = name or f"rerank({candidates.name})"

    @property
    def name(self) -> str:
        return self._name

    async def retrieve(self, request: RetrievalRequest) -> list[Retrieved]:
        shortlist = await self._candidates.retrieve(
            RetrievalRequest(
                query=request.query,
                as_of_round=request.as_of_round,
                limit=request.candidates,
                candidates=request.candidates,
                keywords=request.keywords,
                extra_queries=request.extra_queries,
                question=request.asked,
            )
        )
        if not shortlist:
            return []
        try:
            logits = await self._reranker.scores(
                # The question, not the dense query: under HyDE those differ and
                # scoring against an invented answer is worse than not reranking.
                request.asked,
                [result.memory.text for result in shortlist],
            )
        except Exception as exc:
            _log.warning(
                "rerank.failed", error=f"{type(exc).__name__}: {exc}", candidates=len(shortlist)
            )
            logits = []
        if len(logits) != len(shortlist):
            # Either the model is unavailable or it disagreed about how many
            # documents it was given; neither is a reason to lose the shortlist.
            return shortlist[: request.limit]

        order = sorted(range(len(shortlist)), key=lambda index: logits[index], reverse=True)
        return [
            Retrieved(
                memory=shortlist[index].memory,
                score=confidence(logits[index]),
                components={
                    **shortlist[index].components,
                    # The raw logit, because the squashed score saturates: two
                    # candidates at +7 and +11 both read as 1.0 while the model
                    # is quite sure about which it prefers.
                    "rerank_logit": logits[index],
                    "rerank_rank": float(position + 1),
                },
            )
            for position, index in enumerate(order[: request.limit])
        ]


class MultiQueryRetriever:
    """Retrieve for several dense queries and fuse the rankings.

    Fusion by reciprocal rank again, and for the same reason as 6.2: two
    retrievals over the same corpus produce two orderings whose score scales are
    identical but whose *meanings* differ, and rank is the part that can be
    combined without inventing a normalisation.

    Why not one query containing both questions: an embedding of "what are they
    charging, and what am I allowed to pay" lands between the two and matches
    neither as well as either does alone. Two embeddings keep both.

    The keyword half runs once, on the salient terms, because the terms are a
    property of what is being asked rather than of how it was phrased.
    """

    name = "multi-query"

    def __init__(self, inner: Retriever, *, rrf_k: int = RRF_K) -> None:
        self._inner = inner
        self._rrf_k = rrf_k

    async def retrieve(self, request: RetrievalRequest) -> list[Retrieved]:
        queries = [request.query, *request.extra_queries]
        if len(queries) == 1:
            return await self._inner.retrieve(request)

        runs = [
            await self._inner.retrieve(
                RetrievalRequest(
                    query=query,
                    as_of_round=request.as_of_round,
                    limit=request.candidates,
                    candidates=request.candidates,
                    keywords=request.keywords,
                    question=request.asked,
                )
            )
            for query in queries
        ]
        fused: dict[str, float] = {}
        best: dict[str, Retrieved] = {}
        for run in runs:
            for rank, result in enumerate(run, start=1):
                key = str(result.memory.id)
                fused[key] = fused.get(key, 0.0) + 1.0 / (self._rrf_k + rank)
                if key not in best:
                    best[key] = result
        ordered = sorted(
            fused,
            # Stable, for the same reason 6.2's tie-break is: RRF scores collide,
            # and ranking on a random id makes the suite irreproducible.
            key=lambda key: (-fused[key], -best[key].memory.round, best[key].memory.dedupe_key),
        )
        return [
            Retrieved(
                memory=best[key].memory,
                score=fused[key],
                components={**best[key].components, "rrf_multi": fused[key]},
            )
            for key in ordered[: request.limit]
        ]
