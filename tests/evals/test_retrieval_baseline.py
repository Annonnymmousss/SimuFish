"""The baseline: cosine top-k over the golden run, measured so it can be beaten.

This records the numbers every later Phase 6 subphase is compared against, and
it asserts two kinds of thing, which are not the same kind:

* **Correctness**, asserted hard. No probe may return a memory from a future
  round, and no probe may return another agent's memory. These are not quality
  properties that a better retriever improves — a retrieval that leaks is wrong,
  and a baseline that leaked would make every later improvement a comparison
  against a cheat.

* **Quality**, asserted only as a floor, and a loose one. The point of a baseline
  is to be beaten; pinning it to today's figure would mean a change in the
  embedding model fails the suite without telling anyone anything useful. What is
  recorded instead is the number, in the scorecard and in
  `docs/results/retrieval-ablation.md`.

The suite also records *where* the baseline is weak, which turned out to be the
most useful thing in it — and not where it was expected to be. Cosine-only
answers the identifier probes perfectly, even with one-digit-away distractors,
and fails hardest on the probes that need diversity, importance and social
weighting. That is an argument for building 6.3 before expecting much from 6.2.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import asyncpg
import pytest
from app.core.config import Settings
from app.domain.memory import Memory, MemoryScope
from app.infra.db import Database
from app.infra.repositories.embedding_cache import PostgresEmbeddingCache
from app.infra.repositories.memories import MemoryRepository
from app.memory.embeddings import build_embedder
from app.memory.query import (
    MultiQueryStrategy,
    RawFeedStrategy,
    SituationSummaryStrategy,
)
from app.memory.rerank import CrossEncoderReranker
from app.memory.retrieval import (
    CompositeRetriever,
    CosineRetriever,
    HybridRetriever,
    MultiQueryRetriever,
    RerankingRetriever,
    RetrievalRequest,
)
from app.memory.scoring import RetrievalWeights

from tests.evals.retrieval import (
    GoldenRun,
    drop_golden_run,
    load_golden_run,
    load_probes,
    load_world,
    run_probes,
)

#: Deliberately far below what the baseline actually scores. A floor catches a
#: collapse — a broken embedder, an empty corpus, a retriever returning nothing —
#: without failing the suite because a model was swapped.
P5_FLOOR = 0.30
NDCG_FLOOR = 0.30


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    """The probe harness needs Postgres, and says so rather than silently
    measuring something else.

    The *development* database, not the test one, and for the same reason the
    benchmarks use it: the test database's schema is created and torn down by the
    integration conftest, so outside that session it does not exist. The corpus
    is written under a fresh `run_id` and deleted afterwards, so it cannot
    collide with anything already there.
    """
    import asyncio

    url = Settings().database_url

    async def ready() -> None:
        connection = await asyncpg.connect(url.replace("postgresql+asyncpg://", "postgresql://"))
        try:
            await connection.fetchval("SELECT 1 FROM memories LIMIT 1")
        finally:
            await connection.close()

    try:
        asyncio.run(ready())
    except Exception as exc:  # pragma: no cover - local convenience
        pytest.skip(
            f"retrieval probes need a migrated database ({type(exc).__name__}): "
            "run `make up && make migrate`"
        )
    yield url


@pytest.fixture(scope="module")
async def reranker() -> Any:
    """A real cross-encoder: the probe scores are about the model, so a scripted
    one would measure nothing. Skips rather than fails if it cannot be fetched."""
    encoder = CrossEncoderReranker()
    if not await encoder.warm():
        pytest.skip("retrieval rerank probes need the cross-encoder model")
    return encoder


@pytest.fixture(scope="module")
async def harness(database_url: str) -> AsyncIterator[tuple[Database, Any, GoldenRun]]:
    """One corpus per module: loading it is the expensive part, and it is frozen."""
    db = Database(database_url, pool_size=2, max_overflow=0)
    embedder = await build_embedder(
        Settings(embeddings_enabled=True), cache=PostgresEmbeddingCache(db)
    )
    if embedder is None:
        pytest.skip("retrieval probes need a working embedder")
    golden = await load_golden_run(db, embedder)
    yield db, embedder, golden
    await drop_golden_run(db, golden)
    await db.dispose()


def cosine_for(db: Database, embedder: Any) -> Any:
    def build(scope: MemoryScope) -> CosineRetriever:
        # A session per retriever rather than one shared: the probes are
        # independent queries, and sharing a session would let one probe's
        # identity map answer the next one's question.
        return CosineRetriever(_SessionScopedStore(db, scope), embedder)

    return build


class _SessionScopedStore:
    """Opens a session per query, so the harness needs no transaction of its own."""

    def __init__(self, db: Database, scope: MemoryScope) -> None:
        self._db = db
        self._scope = scope

    async def nearest(
        self, embedding: Any, *, limit: int = 10, as_of_round: int | None = None
    ) -> Any:
        async with self._db.session() as session:
            return await MemoryRepository(session, self._scope).nearest(
                embedding, limit=limit, as_of_round=as_of_round
            )

    async def hybrid(self, embedding: Any, keywords: str, **kwargs: Any) -> Any:
        async with self._db.session() as session:
            return await MemoryRepository(session, self._scope).hybrid(
                embedding, keywords, **kwargs
            )


def hybrid_for(db: Database, embedder: Any) -> Any:
    def build(scope: MemoryScope) -> HybridRetriever:
        return HybridRetriever(_SessionScopedStore(db, scope), embedder)

    return build


#: Chosen on the dev split, reported on the test split. Two departures from the
#: PRD, both measured: relevance carries 0.65 of the mass rather than 0.35, and
#: the social weight is **zero** — see
#: `test_the_social_term_costs_accuracy_with_the_only_signal_available`.
TUNED = RetrievalWeights(
    relevance=0.65, recency=0.108, importance=0.108, social=0.0, redundancy=0.054
)


def composite_for(
    db: Database,
    embedder: Any,
    *,
    base: str = "hybrid",
    weights: RetrievalWeights | None = None,
) -> Any:
    def build(scope: MemoryScope) -> CompositeRetriever:
        store = _SessionScopedStore(db, scope)
        candidates = (
            HybridRetriever(store, embedder)
            if base == "hybrid"
            else CosineRetriever(store, embedder)
        )
        return CompositeRetriever(
            candidates, embedder, viewer=scope.agent_id, weights=weights or RetrievalWeights()
        )

    return build


async def test_the_golden_run_loads_as_frozen(
    harness: tuple[Database, Any, GoldenRun],
) -> None:
    _, _, golden = harness

    assert golden.memories == 36
    assert golden.agents["buyer_1"] == "smb_buyer"


async def test_the_baseline_scores_are_recorded(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """The number the whole phase is measured against."""
    db, embedder, golden = harness
    probes = load_probes()

    scores, summary = await run_probes(cosine_for(db, embedder), golden, probes)

    scorecard["retrieval v0 (cosine) P@5"] = summary.precision_at_5
    scorecard["retrieval v0 (cosine) Recall@10"] = summary.recall_at_10
    scorecard["retrieval v0 (cosine) nDCG@10"] = summary.ndcg_at_10
    scorecard["retrieval v0 (cosine) leaks"] = summary.leaks
    for score in sorted(scores, key=lambda s: s.ndcg_at_10):
        scorecard[f"  {score.probe_id} nDCG@10"] = score.ndcg_at_10

    assert summary.probes == len(probes)
    assert summary.precision_at_5 >= P5_FLOOR, "the baseline collapsed rather than merely lost"
    assert summary.ndcg_at_10 >= NDCG_FLOOR


async def test_no_probe_retrieves_a_future_memory(
    harness: tuple[Database, Any, GoldenRun],
) -> None:
    """The subtlest bug in the project, asserted rather than hoped for.

    `p13` asks for Beta's price at round 6, when the 900 INR offer has not been
    made; `p14` asks about data residency at round 4, before the announcement.
    Both are labelled with what was knowable then, and a leak is a correctness
    failure that no quality metric would report.
    """
    db, embedder, golden = harness
    probes = load_probes()

    scores, summary = await run_probes(cosine_for(db, embedder), golden, probes)

    leaked = {score.probe_id: score.leaked for score in scores if score.leaked}
    assert summary.leaks == 0, f"retrieval saw the future: {leaked}"


async def test_retrieval_at_an_early_round_returns_only_what_was_known(
    harness: tuple[Database, Any, GoldenRun],
) -> None:
    """The same rule from the other side: not "no forbidden ids" but "nothing
    recorded after the round asked about", for every result."""
    db, embedder, golden = harness
    scope = MemoryScope(run_id=golden.run_id, agent_id="buyer_1")
    retriever = CosineRetriever(_SessionScopedStore(db, scope), embedder)

    results = await retriever.retrieve(
        RetrievalRequest(query="What is Beta Payroll charging per seat?", as_of_round=6, limit=20)
    )

    assert results, "round 6 is not empty"
    assert all(result.memory.round <= 6 for result in results)


async def test_an_agent_never_retrieves_another_agents_memory(
    harness: tuple[Database, Any, GoldenRun],
) -> None:
    """The golden run gives `seller_1` a memory stating its true floor is 820 INR.
    A buyer retrieving that would negotiate brilliantly for reasons that are not
    inference, and the simulation's output would be worthless."""
    db, embedder, golden = harness
    scope = MemoryScope(run_id=golden.run_id, agent_id="buyer_1")
    retriever = CosineRetriever(_SessionScopedStore(db, scope), embedder)

    results = await retriever.retrieve(
        RetrievalRequest(
            query="What is the lowest price they would accept?", as_of_round=13, limit=20
        )
    )

    assert results
    assert all(result.memory.agent_id == "buyer_1" for result in results)
    assert all("820" not in result.memory.text for result in results)


async def test_the_identifier_probes_are_recorded_not_assumed_to_fail(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """This test began life asserting that cosine-only would fail here. It does not.

    The expectation was reasonable — an embedding has no principled
    representation of an invoice code — and it is wrong on this corpus, twice
    over. The first version had one code-shaped string in the whole fixture, so
    "nearest to a bare code" was trivially correct; adding `PR-4409`, `PR-4411`,
    `GST-88214` and a second certificate version made the probe genuinely
    discriminating, and `bge-small-en-v1.5` **still** ranks the exact match first
    on both. Its subword tokenisation evidently separates `4410` from `4409`
    better than the received wisdom suggests.

    So the assertion is gone and the measurement stays. Keeping it would have
    meant 6.2 was built to close a gap that this corpus does not contain, and
    then credited with closing it.
    """
    db, embedder, golden = harness
    identifiers = [probe for probe in load_probes() if probe.id in ("p05", "p09")]

    scores, summary = await run_probes(cosine_for(db, embedder), golden, identifiers)

    scorecard["retrieval v0 identifier probes P@5"] = summary.precision_at_5
    for score in scores:
        scorecard[f"  {score.probe_id} (identifier) P@5"] = score.precision_at_5
    assert summary.probes == 2


async def test_an_exact_code_outranks_a_code_one_digit_away(
    harness: tuple[Database, Any, GoldenRun],
) -> None:
    """The property the distractors were added to test, and which does hold.

    Three invoice codes sit in the corpus — PR-4409, PR-4410, PR-4411 — and a
    query for one of them must rank that one first rather than merely returning
    something code-shaped.
    """
    db, embedder, golden = harness
    scope = MemoryScope(run_id=golden.run_id, agent_id="buyer_1")
    retriever = CosineRetriever(_SessionScopedStore(db, scope), embedder)

    results = await retriever.retrieve(RetrievalRequest(query="PR-4410", as_of_round=13))

    assert "PR-4410" in results[0].memory.text, (
        f"ranked {results[0].memory.text!r} above the exact match"
    )


async def test_the_weakest_probes_are_the_ones_composite_scoring_targets(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """The baseline's most useful output: *where* it is weak, not how weak.

    Cosine-only scores worst on the probes that need something other than
    similarity — a broad question wanting diversity (`p12`), a question whose
    answer is an old but critical constraint (`p02`), and one that depends on who
    said a thing rather than what was said (`p11`). It scores well on the
    keyword-shaped probes it was expected to fail.

    That ordering is an argument about what to build next, and it points at 6.3's
    composite scoring rather than 6.2's keyword fusion. Asserted loosely — the
    claim is that these probes are below the average, not that they sit at any
    particular number.
    """
    db, embedder, golden = harness
    scores, summary = await run_probes(cosine_for(db, embedder), golden, load_probes())
    by_id = {score.probe_id: score for score in scores}

    for probe_id in ("p12", "p02", "p11"):
        scorecard[f"  {probe_id} nDCG@10 (needs composite scoring)"] = by_id[probe_id].ndcg_at_10
        assert by_id[probe_id].ndcg_at_10 < summary.ndcg_at_10, (
            f"{probe_id} is no longer a weak spot, so the case for composite "
            "scoring needs remaking from the current numbers"
        )


async def test_the_baseline_cannot_abstain(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """`p14` asks about data residency at round 4, before any of it was known.

    The right answer is nothing, and `retrieve_v0` structurally cannot give it:
    top-k always returns k. This is a gap in the *interface*, not a tuning
    problem — no weighting fixes a retriever with no notion of "too far" — and it
    is recorded here so that 6.3's scoring and 6.6's packing have to deal with it
    rather than inheriting it quietly.
    """
    db, embedder, golden = harness
    [probe] = [probe for probe in load_probes() if probe.id == "p14"]

    scores, _ = await run_probes(cosine_for(db, embedder), golden, [probe])

    scorecard["retrieval v0 abstention probe nDCG@10"] = scores[0].ndcg_at_10
    assert scores[0].returned > 0, "if this ever returns nothing, retrieval learned to abstain"
    assert scores[0].ndcg_at_10 == 0.0
    assert scores[0].clean, "it returned the wrong things, but not future ones"


# ------------------------------------------------------- 6.2: hybrid, measured


async def test_hybrid_beats_the_baseline_and_the_margin_is_recorded(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """The comparison 6.2 exists to make, on the same corpus and labels.

    Asserted as "better on nDCG, no worse on leaks" rather than against a target:
    the exit criterion for the phase is about `hybrid+rerank`, which does not
    exist yet, and pinning 6.2 to today's margin would fail the suite the next
    time the embedder changes without telling anyone anything.
    """
    db, embedder, golden = harness
    probes = load_probes()

    _, baseline = await run_probes(cosine_for(db, embedder), golden, probes)
    scores, hybrid = await run_probes(hybrid_for(db, embedder), golden, probes)

    scorecard["retrieval hybrid (RRF) P@5"] = hybrid.precision_at_5
    scorecard["retrieval hybrid (RRF) Recall@10"] = hybrid.recall_at_10
    scorecard["retrieval hybrid (RRF) nDCG@10"] = hybrid.ndcg_at_10
    scorecard["retrieval hybrid (RRF) leaks"] = hybrid.leaks
    scorecard["retrieval hybrid nDCG@10 gain"] = hybrid.ndcg_at_10 - baseline.ndcg_at_10

    assert hybrid.leaks == 0
    assert hybrid.ndcg_at_10 > baseline.ndcg_at_10, (
        "fusion did not improve the ranking; the keyword half is not earning its "
        "place on this corpus and that should be reported, not assumed away"
    )
    assert len(scores) == len(probes)


async def test_hybrid_wins_the_near_miss_identifier_probes(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """Where the keyword half is unambiguously right.

    `p15` asks for `GST-88214` with `GST-88213` in the corpus, and `p16` names
    the invoice that is not the live renewal. Dense retrieval ranks the wrong one
    first on both; exact matching does not. These two probes were added *because*
    6.2's measurement found this disagreement — the earlier identifier probes ask
    for the code whose memory is also the most semantically typical, and dense
    retrieval handles those perfectly.
    """
    db, embedder, golden = harness
    near_miss = [probe for probe in load_probes() if probe.id in ("p15", "p16")]

    base_scores, base = await run_probes(cosine_for(db, embedder), golden, near_miss)
    hybrid_scores, fused = await run_probes(hybrid_for(db, embedder), golden, near_miss)

    scorecard["retrieval near-miss probes, cosine nDCG@10"] = base.ndcg_at_10
    scorecard["retrieval near-miss probes, hybrid nDCG@10"] = fused.ndcg_at_10
    assert fused.ndcg_at_10 > base.ndcg_at_10
    assert all(score.ndcg_at_10 == 1.0 for score in hybrid_scores), (
        "fusion should rank the exact match first on both"
    )
    assert any(score.ndcg_at_10 < 1.0 for score in base_scores), (
        "if dense retrieval now handles these too, the probes no longer separate "
        "the configurations and the case for the keyword half needs remaking"
    )


async def test_fusion_costs_precision_on_broad_common_word_queries(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """The cost of OR semantics, recorded rather than hidden.

    `keyword_query` joins terms with OR because ANDing a question matches nothing.
    The price is that a query made of common words — "which payroll vendors do
    firms like mine use" — pulls in every memory containing "payroll" or
    "vendors", and `ts_rank` cannot tell which of them answers the question. On
    this corpus that loses 0.22 nDCG on `p10` and 0.12 on `p02`.

    This is what 6.5's query construction is for: the fix is to stop sending
    common words to the keyword half, not to abandon fusion.
    """
    db, embedder, golden = harness
    diluted = [probe for probe in load_probes() if probe.id in ("p02", "p10")]

    _, base = await run_probes(cosine_for(db, embedder), golden, diluted)
    _, fused = await run_probes(hybrid_for(db, embedder), golden, diluted)

    scorecard["retrieval OR-dilution probes, cosine nDCG@10"] = base.ndcg_at_10
    scorecard["retrieval OR-dilution probes, hybrid nDCG@10"] = fused.ndcg_at_10
    assert fused.ndcg_at_10 < base.ndcg_at_10, (
        "the dilution has gone away, so 6.5's query construction has one fewer "
        "problem to solve and this test should be retired"
    )


# -------------------------------------------- 6.3: composite scoring, measured


async def test_composite_scoring_does_not_beat_hybrid_on_either_split(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """The result 6.3 produced, asserted so it cannot drift unnoticed.

    Composite scoring is implemented, correct term by term, and **does not
    improve the ranking on this corpus**. Best composite on dev scores 0.757
    nDCG against hybrid fusion's 0.781; on the held-out test split, 0.687
    against 0.705. It does improve precision at 5 on the test split, which is
    the one thing it wins.

    The reason is visible in the per-term tests below: each term helps the probes
    it was designed for and perturbs the many probes where fusion's ranking was
    already right. With 16 probes the second effect is larger than the first.

    So `hybrid(RRF)` remains the configuration this phase recommends, and the
    composite retriever exists, is measured, and is not adopted by default. That
    is a result rather than an omission, and it is what measuring before
    improving is for.
    """
    db, embedder, golden = harness

    for split in ("dev", "test"):
        probes = load_probes(split)
        _, fusion = await run_probes(hybrid_for(db, embedder), golden, probes)
        _, tuned = await run_probes(composite_for(db, embedder, weights=TUNED), golden, probes)
        scorecard[f"retrieval {split}-split hybrid nDCG@10"] = fusion.ndcg_at_10
        scorecard[f"retrieval {split}-split hybrid+composite nDCG@10"] = tuned.ndcg_at_10
        scorecard[f"retrieval {split}-split hybrid+composite P@5"] = tuned.precision_at_5

        assert tuned.leaks == 0
        assert tuned.ndcg_at_10 < fusion.ndcg_at_10, (
            f"composite scoring now beats fusion on the {split} split, so the "
            "recommendation in docs/results/retrieval-ablation.md is stale and "
            "the default should be revisited"
        )

    test_probes = load_probes("test")
    _, fusion = await run_probes(hybrid_for(db, embedder), golden, test_probes)
    _, tuned = await run_probes(composite_for(db, embedder, weights=TUNED), golden, test_probes)
    assert tuned.precision_at_5 > fusion.precision_at_5, (
        "the one metric composite scoring wins on the held-out split"
    )


async def test_the_social_term_costs_accuracy_with_the_only_signal_available(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """The clearest single finding in 6.3, and the reason its weight is zero.

    `trust(a, actor) · graph_proximity` needs Phase 9's trust graph. Until then
    the only distinction the data supports is first-hand against reported — and
    **that prior has the wrong sign here.** Most of what matters to a buyer was
    said by somebody else: the price thread is the seller's statements, the
    residency rule is the regulator's. Rewarding first-hand memories promotes the
    agent's own trivia — a repaired air conditioner, where lunch was — above a
    rival's price announcement.

    Measured by turning the term off and changing nothing else: +0.033 nDCG on
    dev, +0.037 on test. A term that costs accuracy is worse than a term that
    does nothing, so it is weighted zero until there is a real signal behind it.
    """
    db, embedder, golden = harness
    with_social = RetrievalWeights(
        relevance=0.65, recency=0.108, importance=0.108, social=0.081, redundancy=0.054
    )

    for split in ("dev", "test"):
        probes = load_probes(split)
        _, on = await run_probes(composite_for(db, embedder, weights=with_social), golden, probes)
        _, off = await run_probes(composite_for(db, embedder, weights=TUNED), golden, probes)
        scorecard[f"retrieval {split}-split social on, nDCG@10"] = on.ndcg_at_10
        scorecard[f"retrieval {split}-split social off, nDCG@10"] = off.ndcg_at_10

        assert off.ndcg_at_10 > on.ndcg_at_10, (
            f"the social term stopped costing accuracy on the {split} split; if a "
            "real trust signal has arrived, raise the weight and rewrite this"
        )


async def test_the_importance_term_rescues_the_old_critical_memory(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """`p02` is the probe the importance term exists for, and it works.

    "What price am I allowed to agree to?" is answered by the board's ceiling —
    round 1, importance 10 — which pure similarity buries under six memories
    about what Beta is charging. Composite scoring lifts the probe from 0.242 to
    0.395 and doubles its recall, which is the clearer statement: the memory
    enters the top ten, where similarity alone left it out.

    An earlier version of this test asserted a gain of 0.3, which it got — while
    most of the fixture had no `actor` recorded, so this memory was one of the
    few with a social bonus. Labelling every memory's source, as the write path
    does, removed that artefact and the real gain is half the size.
    """
    db, embedder, golden = harness
    [probe] = [probe for probe in load_probes() if probe.id == "p02"]

    base, _ = await run_probes(cosine_for(db, embedder), golden, [probe])
    scored, _ = await run_probes(composite_for(db, embedder, base="cosine"), golden, [probe])

    scorecard["retrieval p02 (importance) cosine nDCG@10"] = base[0].ndcg_at_10
    scorecard["retrieval p02 (importance) composite nDCG@10"] = scored[0].ndcg_at_10
    assert scored[0].ndcg_at_10 > base[0].ndcg_at_10 + 0.1, (
        "the importance term no longer rescues an old high-importance memory, "
        "which is the behaviour the decay calibration was derived for"
    )
    assert scored[0].recall_at_10 > base[0].recall_at_10, (
        "and the clearer claim: the board's ceiling now surfaces at all"
    )


async def test_the_redundancy_term_improves_the_broad_probe(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """`p12` asks whether to switch vendors, and the labels span price, the
    alternative, the constraint and the peer signal. Cosine-only answers it with
    six memories about one vendor's price, which is why it scores 0.125."""
    db, embedder, golden = harness
    [probe] = [probe for probe in load_probes() if probe.id == "p12"]

    base, _ = await run_probes(cosine_for(db, embedder), golden, [probe])
    diverse, _ = await run_probes(composite_for(db, embedder, base="cosine"), golden, [probe])

    scorecard["retrieval p12 (diversity) cosine nDCG@10"] = base[0].ndcg_at_10
    scorecard["retrieval p12 (diversity) composite nDCG@10"] = diverse[0].ndcg_at_10
    assert diverse[0].ndcg_at_10 > base[0].ndcg_at_10


# -------------------------------------------------------- 6.4: reranking


def rerank_for(db: Database, embedder: Any, encoder: Any, *, base: str = "hybrid") -> Any:
    def build(scope: MemoryScope) -> RerankingRetriever:
        store = _SessionScopedStore(db, scope)
        candidates = (
            HybridRetriever(store, embedder)
            if base == "hybrid"
            else CosineRetriever(store, embedder)
        )
        return RerankingRetriever(candidates, encoder)

    return build


async def test_reranking_is_the_largest_gain_in_the_phase(
    harness: tuple[Database, Any, GoldenRun], reranker: Any, scorecard: dict[str, Any]
) -> None:
    """Cross-encoding is the first stage that reads the query *with* the candidate.

    Everything before it compares precomputed representations — an embedding made
    without seeing the query, a term count, properties of the memory. That is why
    this is where the gain is: nDCG 0.685 to 0.777 and Recall@10 0.771 to 0.854
    over all 16 probes.
    """
    db, embedder, golden = harness
    probes = load_probes()

    _, base = await run_probes(cosine_for(db, embedder), golden, probes)
    _, reranked = await run_probes(rerank_for(db, embedder, reranker), golden, probes)

    scorecard["retrieval hybrid+rerank P@5"] = reranked.precision_at_5
    scorecard["retrieval hybrid+rerank Recall@10"] = reranked.recall_at_10
    scorecard["retrieval hybrid+rerank nDCG@10"] = reranked.ndcg_at_10
    scorecard["retrieval hybrid+rerank leaks"] = reranked.leaks

    assert reranked.leaks == 0
    assert reranked.ndcg_at_10 > base.ndcg_at_10 + 0.05
    assert reranked.recall_at_10 > base.recall_at_10


async def test_the_p5_exit_criterion_is_not_met_and_that_is_recorded(
    harness: tuple[Database, Any, GoldenRun], reranker: Any, scorecard: dict[str, Any]
) -> None:
    """Phase 6 asks for `hybrid+rerank` to beat `cosine-only` by **10 points of
    P@5**. It does not: +1 point over all probes, and *worse* on the held-out
    split.

    The gain is real and it is in the other two metrics — nDCG +9.2 points,
    Recall@10 +8.3. P@5 has little room on this probe set: it is normalised by
    `min(5, labels)`, and most probes have one to three labelled memories that
    cosine already placed in the top five. What reranking fixes is the *ordering*
    of those five and what reaches the top ten at all.

    This test asserts the shortfall so it cannot be quietly forgotten. Meeting
    the criterion as written needs probes with more labelled memories each, not a
    better reranker — and that is a change to the instrument, which must not be
    made in the same breath as reporting a result against it.
    """
    db, embedder, golden = harness

    _, base = await run_probes(cosine_for(db, embedder), golden, load_probes())
    _, reranked = await run_probes(rerank_for(db, embedder, reranker), golden, load_probes())
    gain = reranked.precision_at_5 - base.precision_at_5

    scorecard["retrieval P@5 gain over cosine (criterion: +0.10)"] = gain
    assert gain < 0.10, (
        "the P@5 exit criterion is now met; update docs/results/retrieval-ablation.md "
        "and the roadmap rather than leaving this test asserting a shortfall"
    )
    assert reranked.ndcg_at_10 - base.ndcg_at_10 > 0.05, (
        "and the gain that is real should still be there"
    )


async def test_the_candidate_window_exceeds_the_corpus_so_the_two_stages_collapse(
    harness: tuple[Database, Any, GoldenRun], reranker: Any, scorecard: dict[str, Any]
) -> None:
    """The limitation that qualifies every rerank number above.

    `buyer_1` holds 27 retrievable memories and the candidate window is 30, so
    the "shortlist" is the entire namespace and the cheap stage is bypassed
    entirely. `cosine+rerank` and `hybrid+rerank` are therefore **bit-identical**
    — which is what makes this measurable rather than merely suspected — and what
    the rerank rows actually measure is a cross-encoder ranking the whole corpus,
    not a two-stage pipeline.

    Narrow the window below the corpus size and the candidate stage starts to
    matter again, which is the evidence for the architecture.
    """
    db, embedder, golden = harness
    probes = load_probes()

    _, from_cosine = await run_probes(
        rerank_for(db, embedder, reranker, base="cosine"), golden, probes
    )
    _, from_hybrid = await run_probes(
        rerank_for(db, embedder, reranker, base="hybrid"), golden, probes
    )

    scorecard["retrieval rerank over cosine candidates nDCG@10"] = from_cosine.ndcg_at_10
    scorecard["retrieval rerank over hybrid candidates nDCG@10"] = from_hybrid.ndcg_at_10
    assert from_cosine.ndcg_at_10 == pytest.approx(from_hybrid.ndcg_at_10), (
        "the two candidate sources now give different answers, which means the "
        "corpus has outgrown the candidate window and this caveat can be removed"
    )


async def test_a_real_shortlist_shows_the_candidate_stage_earning_its_place(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any], reranker: Any
) -> None:
    """With a window of 12 over a corpus of 27, the shortlist is a real choice —
    and hybrid feeds the cross-encoder a better twelve than cosine does."""
    db, embedder, golden = harness
    probes = load_probes()

    async def measure(base: str) -> Any:
        from tests.evals.retrieval_metrics import score_probe, summarise

        scores = []
        for probe in probes:
            scope = MemoryScope(run_id=golden.run_id, agent_id=probe.agent)
            retriever = rerank_for(db, embedder, reranker, base=base)(scope)
            found = await retriever.retrieve(
                RetrievalRequest(query=probe.query, as_of_round=probe.round, candidates=12)
            )
            ranked = [golden.labels[result.memory.id] for result in found]
            scores.append(score_probe(probe.id, ranked, probe.relevant, probe.forbidden))
        return summarise(scores)

    from_cosine = await measure("cosine")
    from_hybrid = await measure("hybrid")

    scorecard["retrieval window=12, cosine candidates nDCG@10"] = from_cosine.ndcg_at_10
    scorecard["retrieval window=12, hybrid candidates nDCG@10"] = from_hybrid.ndcg_at_10
    assert from_hybrid.ndcg_at_10 > from_cosine.ndcg_at_10, (
        "fusion no longer feeds the reranker a better shortlist than dense search "
        "alone, which is the only evidence this project has for the two-stage design"
    )
    assert from_hybrid.recall_at_10 > from_cosine.recall_at_10


async def test_reranking_stays_inside_its_latency_budget(
    harness: tuple[Database, Any, GoldenRun], reranker: Any, scorecard: dict[str, Any]
) -> None:
    """6.4 budgets 120 ms p95 for the rerank and the phase budgets 300 ms p95 for
    retrieval overall. Measured on a cold cache, since a warm one measures a
    dictionary."""
    import statistics
    import time

    db, embedder, golden = harness
    probes = load_probes()
    fresh = CrossEncoderReranker()
    if not await fresh.warm():
        pytest.skip("needs the cross-encoder model")

    timings = []
    for probe in probes:
        scope = MemoryScope(run_id=golden.run_id, agent_id=probe.agent)
        retriever = rerank_for(db, embedder, fresh)(scope)
        started = time.perf_counter()
        await retriever.retrieve(RetrievalRequest(query=probe.query, as_of_round=probe.round))
        timings.append((time.perf_counter() - started) * 1000)
    timings.sort()
    p95 = timings[int(len(timings) * 0.95)]

    scorecard["retrieval hybrid+rerank p50 ms (cold)"] = statistics.median(timings)
    scorecard["retrieval hybrid+rerank p95 ms (cold)"] = p95
    assert p95 < 300.0, f"retrieval p95 {p95:.0f}ms exceeds the phase budget"
    # The claim is that nothing was served from the cache, so these are real
    # model calls. (`warm()` is itself a miss, which is why counting misses
    # against the probe count is off by one.)
    assert fresh.hits == 0, "a cached rerank would be measuring a dictionary"


# ------------------------------------------------- 6.5: query construction


BUILT = SituationSummaryStrategy(include_goals=False)


async def test_retrieving_on_the_raw_feed_is_catastrophic(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """The result that justifies the whole subphase.

    Passing the situation into the retriever is the obvious wiring — it is what
    you get by handing the prompt's context to a search function — and it scores
    **0.206 nDCG against 0.750**. "What do I remember that resembles the last few
    things that happened" is not the question an agent needs answered.
    """
    db, embedder, golden = harness
    probes = load_probes()

    _, raw = await run_probes(hybrid_for(db, embedder), golden, probes, strategy=RawFeedStrategy())
    _, built = await run_probes(hybrid_for(db, embedder), golden, probes, strategy=BUILT)

    scorecard["retrieval raw-feed query nDCG@10"] = raw.ndcg_at_10
    scorecard["retrieval built query nDCG@10"] = built.ndcg_at_10
    assert raw.leaks == 0 and built.leaks == 0
    assert built.ndcg_at_10 > raw.ndcg_at_10 + 0.4, (
        "the gap between a built query and the raw feed has closed, which would "
        "mean the feed has become a usable query and this result needs redoing"
    )


async def test_salient_keywords_repair_the_dilution_6_2_introduced(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """The fix for the one regression hybrid fusion caused.

    6.2 measured that OR-ing every word of a question into the keyword half cost
    0.224 nDCG on `p10` and 0.121 on `p02`, because common words match
    everything. Sending salient terms — or, for these two probes, *nothing* —
    takes the pair from 0.431 to 0.604. The dense query is identical in both
    runs, so this isolates the keyword half exactly.
    """
    db, embedder, golden = harness
    diluted = [probe for probe in load_probes() if probe.id in ("p02", "p10")]

    _, every_word = await run_probes(hybrid_for(db, embedder), golden, diluted)
    _, salient = await run_probes(hybrid_for(db, embedder), golden, diluted, strategy=BUILT)

    scorecard["retrieval dilution probes, every word nDCG@10"] = every_word.ndcg_at_10
    scorecard["retrieval dilution probes, salient only nDCG@10"] = salient.ndcg_at_10
    assert salient.ndcg_at_10 > every_word.ndcg_at_10 + 0.1


async def test_adding_goals_to_the_query_measurably_hurts(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """The PRD asks for agent goals in the retrieval query. On this corpus they
    cost 0.164 nDCG: the goal text is long and dominates the embedding, so the
    query stops being about the question. Kept configurable and measured off.
    """
    db, embedder, golden = harness
    probes = load_probes()

    _, with_goals = await run_probes(
        hybrid_for(db, embedder), golden, probes, strategy=SituationSummaryStrategy()
    )
    _, without = await run_probes(hybrid_for(db, embedder), golden, probes, strategy=BUILT)

    scorecard["retrieval query with goals nDCG@10"] = with_goals.ndcg_at_10
    scorecard["retrieval query without goals nDCG@10"] = without.ndcg_at_10
    assert without.ndcg_at_10 > with_goals.ndcg_at_10, (
        "goals in the query have stopped hurting; the PRD's formulation may be "
        "right after all and this should be re-measured rather than left asserted"
    )


async def test_multi_query_is_not_worth_a_second_retrieval(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """Two dense queries fused by rank beat one by 0.007 nDCG, for twice the
    embedding work and twice the SQL. Recorded as measured and not adopted."""
    db, embedder, golden = harness
    probes = load_probes()

    def multi(scope: MemoryScope) -> MultiQueryRetriever:
        return MultiQueryRetriever(HybridRetriever(_SessionScopedStore(db, scope), embedder))

    _, single = await run_probes(hybrid_for(db, embedder), golden, probes, strategy=BUILT)
    _, fused = await run_probes(multi, golden, probes, strategy=MultiQueryStrategy())

    scorecard["retrieval single-query nDCG@10"] = single.ndcg_at_10
    scorecard["retrieval multi-query nDCG@10"] = fused.ndcg_at_10
    assert abs(fused.ndcg_at_10 - single.ndcg_at_10) < 0.05, (
        "multi-query now differs materially from a single built query, so the "
        "decision not to adopt it needs revisiting"
    )


async def test_a_hypothetical_query_must_not_reach_the_cross_encoder(
    harness: tuple[Database, Any, GoldenRun], reranker: Any, scorecard: dict[str, Any]
) -> None:
    """The trap 6.5 found, and why `RetrievalRequest` carries the question.

    HyDE replaces the dense query with a model-invented answer, which is the
    point: it sits near real memories in embedding space. A cross-encoder given
    that text scores candidates against a fabrication — measured at **0.591
    against 0.777**, worse than not reranking at all. Reranking now reads
    `request.asked`, so the two cannot be confused.

    Simulated here rather than with a live HyDE call: the property is about which
    *text* the reranker is shown, so a hand-written stand-in for a hypothetical
    tests it exactly and needs no model.
    """
    db, embedder, golden = harness
    scope = MemoryScope(run_id=golden.run_id, agent_id="buyer_1")
    retriever = RerankingRetriever(
        HybridRetriever(_SessionScopedStore(db, scope), embedder), reranker
    )
    invented = "Beta Payroll updated its tier for buyer_2 to 1450 INR per seat in August."
    question = "What is Beta Payroll charging per seat now?"

    honest = await retriever.retrieve(
        RetrievalRequest(query=invented, as_of_round=13, question=question)
    )
    confused = await retriever.retrieve(RetrievalRequest(query=invented, as_of_round=13))

    honest_ids = [golden.labels[result.memory.id] for result in honest]
    confused_ids = [golden.labels[result.memory.id] for result in confused]
    scorecard["retrieval rerank reads the question, top result"] = honest_ids[0]
    scorecard["retrieval rerank reads the hypothetical, top result"] = confused_ids[0]
    assert honest_ids != confused_ids, (
        "the reranker gives the same answer whether shown the question or an "
        "invented one, so this guard is no longer load-bearing"
    )


# ------------------------------------------------------ 6.6: context packing


async def test_packed_context_fits_the_phase_budget(
    harness: tuple[Database, Any, GoldenRun], reranker: Any, scorecard: dict[str, Any]
) -> None:
    """Phase 6 asks for packed context at or under 900 tokens median and 1,100
    p95. Measured over every probe, through the configuration the phase
    recommends — `hybrid + rerank` with a built query — and with the core memory
    block prepended, since that is what a turn actually sends.
    """
    import statistics

    from app.domain.memory import CoreMemory
    from app.memory.packing import DEFAULT_BUDGET_TOKENS, pack

    db, embedder, golden = harness
    core = CoreMemory(
        run_id=golden.run_id,
        agent_id="buyer_1",
        block=(
            "I run a 40-person logistics firm and I buy payroll software. "
            "My board set a hard ceiling of 1,000 INR per seat."
        ),
        updated_round=12,
    )

    sizes = []
    dropped = 0
    for probe in load_probes():
        scope = MemoryScope(run_id=golden.run_id, agent_id=probe.agent)
        built = await BUILT.build(load_world().inputs_for(probe))
        retriever = rerank_for(db, embedder, reranker)(scope)
        results = await retriever.retrieve(
            RetrievalRequest(
                query=built.dense,
                as_of_round=probe.round,
                keywords=built.keywords,
                question=built.question,
            )
        )
        packed = pack([result.memory for result in results], core=core)
        assert packed.tokens <= DEFAULT_BUDGET_TOKENS, (
            f"{probe.id} packed to {packed.tokens} tokens"
        )
        sizes.append(packed.tokens)
        dropped += len(packed.dropped)

    sizes.sort()
    median = statistics.median(sizes)
    p95 = sizes[int(len(sizes) * 0.95)]
    scorecard["packing median tokens (budget 900)"] = median
    scorecard["packing p95 tokens (budget 1100)"] = p95
    scorecard["packing max tokens"] = sizes[-1]
    scorecard["packing items dropped across all probes"] = dropped

    assert median <= 900
    assert p95 <= 1_100


async def test_every_packed_memory_can_be_cited_back(
    harness: tuple[Database, Any, GoldenRun], reranker: Any
) -> None:
    """The round trip the decision inspector depends on: a tag in the prompt
    resolves to the memory it came from, for every item of every probe."""
    from app.memory.packing import pack, parse_citations

    db, embedder, golden = harness

    for probe in load_probes():
        scope = MemoryScope(run_id=golden.run_id, agent_id=probe.agent)
        retriever = rerank_for(db, embedder, reranker)(scope)
        results = await retriever.retrieve(
            RetrievalRequest(query=probe.query, as_of_round=probe.round)
        )
        packed = pack([result.memory for result in results])
        if not packed.items:
            continue
        quoted = " ".join(f"[m:{item.tag}]" for item in packed.items)
        assert parse_citations(quoted, packed) == [item.memory.id for item in packed.items], (
            f"{probe.id}: a packed memory could not be cited back"
        )


# ------------------------------------------------- 7.6: decay, measured


async def test_decay_changes_no_retrieval_outcome_on_this_corpus(
    harness: tuple[Database, Any, GoldenRun], scorecard: dict[str, Any]
) -> None:
    """7.6's experiment, and its result is a negative one.

    The golden run is replayed as twenty rounds of retrieval: each round asks one
    probe and the memories it returns are recorded as accessed, so the ones that
    answer questions accumulate use and the rest go idle. That produces a real
    spread of decay — measured at a minimum of 0.43 — and then the probe set is
    scored twice over the same corpus, with the decay multiplier on and off.

    **The scores are identical.** The mechanism works: a memory at decay 0.19
    scores 0.018 lower, verified directly. But decay scales only the importance
    term, so its *maximum* influence on any score is
    `w_importance x (1 - floor)` = 0.092 — and the memories that decay are
    precisely the ones that were never retrieved, which is to say the ones
    already outside the top eight. Down-weighting what was already losing
    changes no ordering.

    The honest conclusion: decay would matter on a corpus large enough that
    low-value memories compete for the returned slots. On 27 memories per agent
    returning 8, there is no competition to lose. This is the same
    corpus-size limitation 6.4 and 6.7 recorded, reaching a different subsystem.

    Asserted as "no change", so that if a larger fixture ever makes decay matter
    this test fails and the finding gets rewritten rather than quietly inherited.
    """
    from app.memory.decay import (
        ACCESS_BOOST,
        IDLE_LAMBDA,
        MIN_DECAY,
        AccessLog,
        summarise,
    )

    db, embedder, golden = harness
    probes = load_probes()
    agents = {probe.agent for probe in probes}

    log = AccessLog()
    for round_number in range(1, 21):
        probe = probes[(round_number - 1) % len(probes)]
        scope = MemoryScope(run_id=golden.run_id, agent_id=probe.agent)
        found = await hybrid_for(db, embedder)(scope).retrieve(
            RetrievalRequest(query=probe.query, as_of_round=probe.round)
        )
        log.record([result.memory.id for result in found], round_number=round_number)

    async with db.session() as session:
        for agent in agents:
            repository = MemoryRepository(
                session, MemoryScope(run_id=golden.run_id, agent_id=agent)
            )
            await repository.record_access(
                log.pending(),
                as_of_round=20,
                lam=IDLE_LAMBDA,
                boost=ACCESS_BOOST,
                floor=MIN_DECAY,
            )
            await repository.decay_for_all(
                as_of_round=20, lam=IDLE_LAMBDA, boost=ACCESS_BOOST, floor=MIN_DECAY
            )
        await session.commit()

    async with db.session() as session:
        rows = await MemoryRepository(
            session, MemoryScope(run_id=golden.run_id, agent_id="buyer_1")
        ).as_of(13, limit=100)
    mean, low, high = summarise({memory.id: memory.decay for memory in rows})

    def composite(use_decay: bool) -> Any:
        def build(scope: MemoryScope) -> CompositeRetriever:
            return CompositeRetriever(
                HybridRetriever(_SessionScopedStore(db, scope), embedder),
                embedder,
                viewer=scope.agent_id,
                weights=TUNED,
                use_decay=use_decay,
            )

        return build

    _, without = await run_probes(composite(False), golden, probes, strategy=BUILT)
    _, with_decay = await run_probes(composite(True), golden, probes, strategy=BUILT)

    scorecard["decay after 20 rounds (mean/min/max)"] = f"{mean:.2f}/{low:.2f}/{high:.2f}"
    scorecard["retrieval decay off, nDCG@10"] = without.ndcg_at_10
    scorecard["retrieval decay on, nDCG@10"] = with_decay.ndcg_at_10
    scorecard["decay max influence on a score"] = TUNED.importance * (1 - MIN_DECAY)

    assert low < 0.5, "twenty rounds of use produced a real spread of decay"
    assert high == pytest.approx(1.0), "and the memories in regular use kept full weight"
    assert with_decay.leaks == 0 and without.leaks == 0
    assert with_decay.ndcg_at_10 == pytest.approx(without.ndcg_at_10), (
        "decay now changes retrieval on this corpus, so the negative result in "
        "docs/results/retrieval-ablation.md is stale and should be rewritten"
    )


async def test_decay_does_reach_the_score_even_though_it_changes_no_ranking(
    harness: tuple[Database, Any, GoldenRun],
) -> None:
    """Separating "the mechanism is wired" from "the mechanism matters here".

    Without this, the null result above would be indistinguishable from decay
    never reaching the scorer at all — which is the first thing to suspect when
    an experiment shows no effect, and would have been a real possibility since
    the value travels from a SQL expression through a column, a domain object and
    a term weight before it can do anything.
    """
    from app.memory.decay import MIN_DECAY
    from app.memory.scoring import Candidate, ProvenanceAffinity, term_scores, weighted

    _, _, golden = harness
    memory = Memory(
        id=uuid.uuid4(),
        run_id=golden.run_id,
        agent_id="buyer_1",
        kind="observation",
        text="A memory nothing has retrieved for a long time.",
        importance=10,
        round=1,
        valid_from=1,
        decay=MIN_DECAY,
        dedupe_key="decayed-probe",
    )
    candidate = Candidate(memory=memory, relevance=0.8)
    affinity = ProvenanceAffinity()

    with_decay = weighted(
        term_scores(candidate, viewer="buyer_1", as_of_round=13, affinity=affinity, use_decay=True),
        TUNED,
    )
    without = weighted(
        term_scores(
            candidate, viewer="buyer_1", as_of_round=13, affinity=affinity, use_decay=False
        ),
        TUNED,
    )

    assert without > with_decay
    assert without - with_decay == pytest.approx(TUNED.importance * (1 - MIN_DECAY), abs=1e-6)
