"""Phase 8.2: real Postgres retrieval, baselines, costs and optional LLM answers.

make up && make migrate
make eval-memory                              # test split, replayed answers; no provider calls
make eval-memory ARGS="--answers live"           # explicitly call and record
make eval-memory ARGS="--answers off"            # retrieval only

Answer scoring is strict reference match, not a calibrated semantic judge.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import statistics
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.core.config import Settings
from app.domain.memory import Memory, MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.llm.cache import FileCacheStore
from app.llm.ledger import InMemoryLedger
from app.llm.pool import ProviderPool
from app.llm.router import ModelRouter
from app.memory.embeddings import CachingEmbedder, Embedder, InMemoryEmbeddingCache, build_embedder
from app.memory.rerank import CrossEncoderReranker, Reranker
from app.memory.retrieval import (
    CompositeRetriever,
    CosineRetriever,
    HybridRetriever,
    RerankingRetriever,
    Retriever,
)
from app.memory.scoring import RetrievalWeights
from sqlalchemy import text
from tests.evals.memory_cases import CASES, Split, load_suite
from tests.evals.memory_replay import load_replay_inputs
from tests.evals.memory_runner import PipelineAnswerer, PortableReplayAnswerer, evaluate_variant

from scripts.retrieval_ablation import Store

# Frozen Phase 6 dev-selected weights; no Phase 8 test tuning.
WEIGHTS = RetrievalWeights(
    relevance=0.65, recency=0.108, importance=0.108, social=0.0, redundancy=0.054
)
VARIANTS = ("full", "cosine-only", "no-rerank")
RUNNER_SOURCE_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


class CheckedReranker:
    """Production may degrade gracefully; a labelled benchmark must disclose it."""

    def __init__(self, inner: Reranker) -> None:
        self.inner = inner
        self.failures = 0

    @property
    def model(self) -> str:
        return self.inner.model

    async def scores(self, query: str, documents: Sequence[str]) -> list[float]:
        try:
            scores = await self.inner.scores(query, documents)
            if len(scores) != len(documents) or any(not math.isfinite(s) for s in scores):
                raise ValueError("invalid reranker scores")
            return scores
        except Exception:
            self.failures += 1
            raise


def build_variant(
    variant: str, db: Database, scope: MemoryScope, embedder: Embedder, reranker: Reranker
) -> Retriever:
    store = Store(db, scope)
    if variant == "cosine-only":
        return CosineRetriever(store, embedder)
    base: Retriever = HybridRetriever(store, embedder)
    if variant == "full":
        base = RerankingRetriever(base, reranker)
    elif variant != "no-rerank":
        raise ValueError(f"unknown variant: {variant}")
    return CompositeRetriever(base, embedder, viewer=scope.agent_id, weights=WEIGHTS)


async def insert_corpus(db: Database, rows: dict[str, Memory], embedder: Embedder) -> None:
    async with db.session() as session:
        for agent in sorted({m.agent_id for m in rows.values()}):
            own = [m for m in rows.values() if m.agent_id == agent]
            repo = MemoryRepository(session, own[0].scope)
            written = await repo.add(own)
            vectors = await embedder.embed([m.text for m in written])
            await repo.set_embeddings(
                {m.id: v for m, v in zip(written, vectors, strict=True)}, model=embedder.model
            )
        await session.commit()
        await session.execute(text("ANALYZE memories"))
        await session.commit()


def render_report(report: dict[str, Any]) -> str:
    lines = [
        "# Memory evaluation — " + report["created_at"],
        "",
        f"Dataset `{report['dataset_version']}`, split **{report['split']}**; "
        f"answers **{report['answer_mode']}**.",
        "",
        "P@5 uses five slots, including missing slots; ranking means exclude empty-gold cases. "
        "MRR is measured over the ten returned ranks. Sparse labels cap attainable P@5; "
        "the ceiling is reported alongside it. Phase 6 normalised P@5 is not comparable.",
        "",
        "| variant | ranking n | P@5 | P@5 ceiling | Recall@10 | nDCG@10 | MRR@10 | "
        "context tokens median (est.) | retrieval p95 ms | violations |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, row in report["variants"].items():
        r = row["ranking"]
        lines.append(
            f"| {name} | {r['count']} | {r['precision_at_5']:.3f} | "
            f"{r['precision_at_5_ceiling']:.3f} | {r['recall_at_10']:.3f} | "
            f"{r['ndcg_at_10']:.3f} | {r['mrr']:.3f} | "
            f"{row['median_context_tokens_estimate']:.0f} | {row['retrieval_p95_ms']:.1f} | "
            f"{row['visibility_violations']} |"
        )
    lines += [
        "",
        "## Ability diagnostics",
        "",
        "Exact accuracy requires an actual answer run, a strict reference match and cited gold "
        "evidence in packed context. It can reject valid paraphrases. It is **not a calibrated "
        "semantic accuracy**. The separate eval-memory-judge command reports frozen-answer "
        "sample diagnostics; those are not scores for fresh retrieval contexts. "
        "Evidence completion is a "
        "retrieval diagnostic, not answer accuracy. An unavailable value is `n/a`, never zero.",
        "",
        "| variant | dimension | n | scored | exact accuracy | evidence complete |",
        "|---|---|---|---|---|---|",
    ]

    def value(number: float | None) -> str:
        return "n/a" if number is None else f"{number:.3f}"

    for name, row in report["variants"].items():
        for dimension, result in row["dimensions"].items():
            lines.append(
                f"| {name} | {dimension} | {result['count']} | {result['scored']} | "
                f"{value(result['exact_accuracy'])} | {value(result['evidence_complete_rate'])} |"
            )
    lines += [
        "",
        "| variant | scored / total | unrecorded contexts | correct abstention | "
        "wrong refusal | answer abstention | "
        "empty retrieval on no-gold |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, row in report["variants"].items():
        lines.append(
            f"| {name} | {row['answer_scored_count']}/{row['answer_count']} | "
            f"{row['replay_context_drift_count']} | {value(row['correct_abstention_rate'])} | "
            f"{value(row['wrong_refusal_rate'])} | {value(row['answer_abstention_rate'])} | "
            f"{value(row['retrieval_empty_rate_on_no_gold'])} |"
        )
    lines += [
        "",
        "## Measurement conditions",
        "",
        "- Fixed 30-candidate shortlist, ten returned ranks, 900-token packed-context budget. "
        "Full is hybrid → rerank → composite/MMR; no-rerank removes only the reranker. "
        "Cosine-only retains the same temporal and namespace constraints.",
        "- Models and every unique query are warmed before timing. Query embeddings use a "
        "shared in-process cache; reranker scores are cold for the first request. "
        "Paired retrieval/ability questions reuse one retrieval, so latency samples are unique. "
        "p95 includes database search and all retrieval stages; excludes startup, loading, "
        "packing and answering. This is a single-pass local measurement, not a load benchmark.",
        "- Tokens use the project's character estimator, not a provider tokenizer. The corpus "
        "is authored and paired suites are correlated. "
        "No thresholds were tuned on this test split.",
        "- JSON includes item rankings, packed evidence, costs, optional raw answers and "
        "response usage. Model failures count as wrong answers. Missing/corrupt baseline "
        "recordings abort; new contexts remain unscored in replay mode. "
        "No semantic judge was called and no Phase 8 exit target is claimed.",
        "",
    ]
    return "\n".join(lines)


async def run(
    settings: Settings,
    *,
    split: Split,
    answer_mode: str,
    output: Path,
    recordings: Path,
) -> dict[str, Any]:
    suite = load_suite()
    run_id = uuid4()
    rows = suite.materialize(run_id)
    db = Database(settings.database_url, pool_size=4, max_overflow=0)
    try:
        embedder = await build_embedder(settings.model_copy(update={"embeddings_enabled": True}))
        if embedder is None:
            raise RuntimeError("embedding model unavailable; refusing synthetic benchmark vectors")
        cached = CachingEmbedder(embedder, InMemoryEmbeddingCache())
        reranker = CrossEncoderReranker(settings.rerank_model)
        if not await reranker.warm():
            raise RuntimeError("reranker unavailable; refusing a silently degraded full baseline")
        checked = CheckedReranker(reranker)
        await insert_corpus(db, rows, cached)
        queries = list(
            dict.fromkeys(
                [p.query for p in suite.probes if p.split == split]
                + [q.question for q in suite.questions if q.split == split]
            )
        )
        await cached.embed(queries)
        answerer: PipelineAnswerer | None = None
        ledger = InMemoryLedger()
        if answer_mode != "off":
            answer_settings = settings.model_copy(
                update={
                    "llm_mode": answer_mode,
                    "llm_failover": False,
                    "llm_provider_override": settings.llm_provider_override or "google",
                }
            )
            pool = ProviderPool(answer_settings)
            router = ModelRouter(
                answer_settings,
                pool,
                cache_store=FileCacheStore(recordings),
                ledger=ledger,
            )
            pipeline = LLMPipeline(router)
            if answer_mode == "replay_only":
                spec = pool.registry.resolve(
                    "persona_turn", override=answer_settings.llm_provider_override
                )
                load_replay_inputs(recordings, suite, rows, model=spec.name, split=split)
                answerer = PortableReplayAnswerer(pipeline)
            else:
                answerer = PipelineAnswerer(pipeline)
        report: dict[str, Any] = {
            "schema_version": 2,
            "measurement": {
                "query_strategy": "question_only",
                "query_embedding_cache": "prewarmed_in_process",
                "retrieval_limit": 10,
                "latency_sampling": "one_per_unique_request",
                "latency_percentile": "nearest_rank",
                "tokens": "project_character_estimate",
            },
            "runner_source_sha256": RUNNER_SOURCE_SHA256,
            "created_at": datetime.now(UTC).isoformat(),
            "dataset_version": suite.corpus.version,
            "fixture_manifest": json.loads((CASES / "manifest.json").read_text()),
            "fixture_manifest_sha256": hashlib.sha256(
                (CASES / "manifest.json").read_bytes()
            ).hexdigest(),
            "split": split,
            "answer_mode": answer_mode,
            "semantic_judge": {"status": "separate_frozen_sample_report", "accuracy": None},
            "answer_replay_policy": "exact_request_only_with_explicit_context_drift",
            "frozen_answer_baseline_validated": answer_mode == "replay_only",
            "embedding_model": cached.model,
            "embedding_dimensions": cached.dimensions,
            "reranker_model": checked.model,
            "answer_prompt_version": PromptRegistry().version("memory.eval_answer"),
            "weights": WEIGHTS.model_dump(),
            "request": {"limit": 10, "candidates": 30, "context_budget_tokens": 900},
            "variants": {},
        }
        for variant in VARIANTS:
            print(f"evaluating {variant} / {split} / answers={answer_mode}", flush=True)

            def build(agent: str, selected: str = variant) -> Retriever:
                return build_variant(
                    selected, db, MemoryScope(run_id=run_id, agent_id=agent), cached, checked
                )

            report["variants"][variant] = await evaluate_variant(
                suite,
                rows,
                build,
                split=split,
                answerer=answerer,
            )
            if checked.failures:
                raise RuntimeError("reranker degraded during evaluation; refusing to publish")
        full = report["variants"]["full"]["ranking"]
        report["baseline_deltas"] = {
            baseline: {
                metric: full[metric] - report["variants"][baseline]["ranking"][metric]
                for metric in ("precision_at_5", "recall_at_10", "ndcg_at_10", "mrr")
            }
            for baseline in ("cosine-only", "no-rerank")
        }
        report["answer_ledger"] = [asdict(entry) for entry in ledger.entries]
        report["answer_cost_usd"] = sum(e["cost_usd"] for e in report["answer_ledger"])
        report["answer_tokens"] = sum(
            e["input_tokens"] + e["output_tokens"] for e in report["answer_ledger"]
        )
        report["answer_provider_latency_median_ms"] = (
            statistics.median(e["latency_ms"] for e in report["answer_ledger"])
            if report["answer_ledger"]
            else None
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        # Serialise first: a schema/encoding failure must not truncate an older report.
        payload = json.dumps(report, indent=2, allow_nan=False) + "\n"
        markdown = render_report(report)
        output.with_suffix(".json").write_text(payload)
        output.with_suffix(".md").write_text(markdown)
        print(markdown)
        return report
    finally:
        # Also clean up after model/replay/insert failures. Never delete another run.
        try:
            async with db.session() as session:
                await session.execute(
                    text("DELETE FROM memories WHERE run_id = :run"), {"run": run_id}
                )
                await session.commit()
        finally:
            await db.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("dev", "test"), default="test")
    parser.add_argument(
        "--answers", choices=("off", "replay_only", "cache_first", "live"), default="replay_only"
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--recordings", type=Path, default=Path("tests/evals/fixtures/memory_answers")
    )
    args = parser.parse_args()
    suffix = "" if args.split == "test" else "-dev"
    output = args.output or Path(
        f"docs/results/memory-eval-{datetime.now(UTC).date()}{suffix}.json"
    )
    asyncio.run(
        run(
            Settings(),
            split=args.split,
            answer_mode=args.answers,
            output=output,
            recordings=args.recordings,
        )
    )


if __name__ == "__main__":
    main()
