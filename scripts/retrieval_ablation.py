"""Regenerate the retrieval ablation table. One command, every row.

    make ablate                 # prints the markdown
    make ablate ARGS="--write"  # replaces the table in docs/results/

The roadmap's requirement is that every row is reproducible with one command,
which rules out a table assembled by hand from several measurement sessions —
the state `docs/results/retrieval-ablation.md` was in while the phase was being
built, and a state in which two rows can drift apart without anyone noticing.

Each configuration is measured on the same corpus, the same probes and the same
labels, through the same harness the eval suite uses. Five numbers per row:

* **P@5 / Recall@10 / nDCG@10** — ranking quality, macro-averaged over probes.
* **tokens** — the median packed context, because a configuration that ranks
  better and costs 400 more tokens a turn is not obviously better.
* **p95 ms** — cold, end to end, including the cross-encoder where present. A
  warm reranker cache measures a dictionary.

Leaks are reported as a column rather than folded into a score: a configuration
that returned a future memory has answered a different question, and no quality
number should be able to absorb that.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.domain.memory import CoreMemory, MemoryScope
from app.infra.db import Database
from app.infra.repositories.embedding_cache import PostgresEmbeddingCache
from app.infra.repositories.memories import MemoryRepository
from app.memory.embeddings import build_embedder
from app.memory.packing import pack
from app.memory.query import QueryStrategy, RawFeedStrategy, SituationSummaryStrategy
from app.memory.rerank import CrossEncoderReranker
from app.memory.retrieval import (
    CompositeRetriever,
    CosineRetriever,
    HybridRetriever,
    RerankingRetriever,
    RetrievalRequest,
    Retriever,
)
from app.memory.scoring import RetrievalWeights
from tests.evals.retrieval import (
    drop_golden_run,
    load_golden_run,
    load_probes,
    load_world,
)
from tests.evals.retrieval_metrics import score_probe, summarise

RESULTS = Path("docs/results/retrieval-ablation.md")
MARKER_START = "<!-- ablation:start -->"
MARKER_END = "<!-- ablation:end -->"

#: The built query, which 6.5 measured as the one to keep.
BUILT = SituationSummaryStrategy(include_goals=False)
#: Relevance-heavy and social-free, chosen on the dev split in 6.3.
TUNED = RetrievalWeights(
    relevance=0.65, recency=0.108, importance=0.108, social=0.0, redundancy=0.054
)


@dataclass
class Row:
    label: str
    precision: float
    recall: float
    ndcg: float
    tokens: float
    p95_ms: float
    leaks: int

    def render(self, best_ndcg: float) -> str:
        mark = "**" if abs(self.ndcg - best_ndcg) < 1e-9 else ""
        return (
            f"| `{self.label}` | {self.precision:.3f} | {self.recall:.3f} | "
            f"{mark}{self.ndcg:.3f}{mark} | {self.tokens:.0f} | {self.p95_ms:.0f} | {self.leaks} |"
        )


class Store:
    """A session per query, so the harness owns no transaction."""

    def __init__(self, db: Database, scope: MemoryScope) -> None:
        self._db = db
        self._scope = scope

    async def nearest(self, embedding: Any, **kwargs: Any) -> Any:
        async with self._db.session() as session:
            return await MemoryRepository(session, self._scope).nearest(embedding, **kwargs)

    async def hybrid(self, embedding: Any, keywords: str, **kwargs: Any) -> Any:
        async with self._db.session() as session:
            return await MemoryRepository(session, self._scope).hybrid(
                embedding, keywords, **kwargs
            )


async def measure(
    db: Database,
    embedder: Any,
    golden: Any,
    *,
    label: str,
    build: Any,
    strategy: QueryStrategy | None,
    candidates: int | None = None,
) -> Row:
    """One configuration, every probe, all five numbers."""
    world = load_world()
    probes = load_probes()
    core = CoreMemory(
        run_id=golden.run_id,
        agent_id="buyer_1",
        block=(
            "I run a 40-person logistics firm and I buy payroll software. "
            "My board set a hard ceiling of 1,000 INR per seat."
        ),
        updated_round=12,
    )
    scores = []
    sizes = []
    timings = []
    for probe in probes:
        scope = MemoryScope(run_id=golden.run_id, agent_id=probe.agent)
        retriever: Retriever = build(scope)
        if strategy is not None:
            built = await strategy.build(world.inputs_for(probe))
            request = RetrievalRequest(
                query=built.dense,
                as_of_round=probe.round,
                keywords=built.keywords,
                extra_queries=built.extra,
                question=built.question or probe.query,
            )
        else:
            request = RetrievalRequest(query=probe.query, as_of_round=probe.round)
        if candidates is not None:
            request = RetrievalRequest(
                query=request.query,
                as_of_round=request.as_of_round,
                limit=request.limit,
                candidates=candidates,
                keywords=request.keywords,
                extra_queries=request.extra_queries,
                question=request.question,
            )
        started = time.perf_counter()
        results = await retriever.retrieve(request)
        timings.append((time.perf_counter() - started) * 1000)
        ranked = [golden.labels[result.memory.id] for result in results]
        scores.append(score_probe(probe.id, ranked, probe.relevant, probe.forbidden))
        sizes.append(pack([result.memory for result in results], core=core).tokens)

    summary = summarise(scores)
    timings.sort()
    return Row(
        label=label,
        precision=summary.precision_at_5,
        recall=summary.recall_at_10,
        ndcg=summary.ndcg_at_10,
        tokens=statistics.median(sizes),
        p95_ms=timings[int(len(timings) * 0.95)],
        leaks=summary.leaks,
    )


def table(rows: list[Row], caption: str) -> str:
    best = max(row.ndcg for row in rows) if rows else 0.0
    head = (
        f"**{caption}**\n\n"
        "| configuration | P@5 | Recall@10 | nDCG@10 | tokens | p95 ms | leaks |\n"
        "|---|---|---|---|---|---|---|"
    )
    return "\n".join([head, *(row.render(best) for row in rows)])


def _replace_table(rendered: str) -> None:
    """Swap the generated block between the markers, leaving the prose alone."""
    document = RESULTS.read_text()
    start = document.index(MARKER_START) + len(MARKER_START)
    end = document.index(MARKER_END)
    RESULTS.write_text(document[:start] + "\n\n" + rendered + "\n\n" + document[end:])


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="replace the table in the results doc")
    arguments = parser.parse_args()

    settings = Settings()
    db = Database(settings.database_url, pool_size=4, max_overflow=0)
    embedder = await build_embedder(
        Settings(embeddings_enabled=True), cache=PostgresEmbeddingCache(db)
    )
    if embedder is None:
        print("no embedder available", file=sys.stderr)
        return 1
    # A fresh reranker per run, so the latency column is cold rather than a
    # measurement of a dictionary.
    reranker = CrossEncoderReranker()
    if not await reranker.warm():
        print("no reranker available", file=sys.stderr)
        return 1

    golden = await load_golden_run(db, embedder)
    try:

        def cosine(scope: MemoryScope) -> Retriever:
            return CosineRetriever(Store(db, scope), embedder)

        def hybrid(scope: MemoryScope) -> Retriever:
            return HybridRetriever(Store(db, scope), embedder)

        def composite(weights: RetrievalWeights, base: Any = None) -> Any:
            def build(scope: MemoryScope) -> Retriever:
                return CompositeRetriever(
                    (base or cosine)(scope),
                    embedder,
                    viewer=scope.agent_id,
                    weights=weights,
                )

            return build

        def reranked(base: Any) -> Any:
            def build(scope: MemoryScope) -> Retriever:
                return RerankingRetriever(base(scope), reranker)

            return build

        only = {"recency": 0.0, "importance": 0.0, "social": 0.0, "redundancy": 0.0}
        plan = [
            ("cosine-only", cosine, None, None),
            ("+recency", composite(RetrievalWeights(**{**only, "recency": 0.20})), None, None),
            (
                "+importance",
                composite(RetrievalWeights(**{**only, "recency": 0.20, "importance": 0.20})),
                None,
                None,
            ),
            ("+social", composite(RetrievalWeights()), None, None),
            ("hybrid(RRF)", hybrid, None, None),
            ("hybrid, built query", hybrid, BUILT, None),
            ("hybrid+rerank", reranked(hybrid), None, None),
            ("hybrid+rerank, built query", reranked(hybrid), BUILT, None),
            (
                "hybrid+rerank+MMR",
                lambda scope: CompositeRetriever(
                    RerankingRetriever(hybrid(scope), reranker),
                    embedder,
                    viewer=scope.agent_id,
                    weights=TUNED,
                ),
                BUILT,
                None,
            ),
            ("raw-feed query (worst case)", hybrid, RawFeedStrategy(), None),
        ]
        rows = [
            await measure(
                db,
                embedder,
                golden,
                label=label,
                build=build,
                strategy=strategy,
                candidates=candidates,
            )
            for label, build, strategy, candidates in plan
        ]

        # The same comparison with a window narrower than one agent's memory, so
        # the candidate stage is a real choice. See the caveat in the results doc.
        # Both query forms, because they interact: the built query sends only
        # salient terms to the keyword half, and for a question made of common
        # words that is *nothing* — so hybrid degenerates to dense-only and its
        # advantage over cosine disappears. Two improvements that partly cancel,
        # which is only visible with both rows present.
        narrow = [
            await measure(
                db, embedder, golden, label=label, build=build, strategy=strategy, candidates=12
            )
            for label, build, strategy in (
                ("cosine+rerank, question as-is", reranked(cosine), None),
                ("hybrid+rerank, question as-is", reranked(hybrid), None),
                ("cosine+rerank, built query", reranked(cosine), BUILT),
                ("hybrid+rerank, built query", reranked(hybrid), BUILT),
            )
        ]

        rendered = "\n\n".join(
            [
                table(rows, "All 16 probes, candidate window 30 (the default)"),
                table(narrow, "Candidate window 12, so the shortlist is a real choice"),
                f"Embedder `{embedder.model}`, reranker `{reranker.model}`, "
                f"{golden.memories} memories across 4 agents and 12 rounds, "
                "RRF k=60, top-8 returned, packed with a core block.",
            ]
        )
        print(rendered)
        if arguments.write:
            # Off the event loop: the file write is blocking, and a benchmark is
            # not the place to be sloppy about that just because it is the end.
            await asyncio.to_thread(_replace_table, rendered)
            print(f"\nwrote {RESULTS}", file=sys.stderr)
    finally:
        await drop_golden_run(db, golden)
        await db.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
