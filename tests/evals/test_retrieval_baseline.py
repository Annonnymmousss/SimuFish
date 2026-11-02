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

from collections.abc import AsyncIterator, Iterator
from typing import Any

import asyncpg
import pytest
from app.core.config import Settings
from app.domain.memory import MemoryScope
from app.infra.db import Database
from app.infra.repositories.embedding_cache import PostgresEmbeddingCache
from app.infra.repositories.memories import MemoryRepository
from app.memory.embeddings import build_embedder
from app.memory.retrieval import (
    CosineRetriever,
    HybridRetriever,
    RetrievalRequest,
)

from tests.evals.retrieval import (
    GoldenRun,
    drop_golden_run,
    load_golden_run,
    load_probes,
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
