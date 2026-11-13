"""CLI orchestration and failed-run cleanup against real Postgres.

Models are controlled here to exercise failure paths quickly. Published numbers
come from the separate real-model make eval-memory run, never these fakes.
"""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from app.core.config import Settings
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from scripts import eval_memory
from sqlalchemy import text

from tests.evals.memory_cases import load_suite

pytestmark = pytest.mark.integration


class Embedder:
    def __init__(self, settings):
        self.model = settings.embedding_model
        self.dimensions = settings.embedding_dim

    async def embed(self, texts):
        return [[1.0] + [0.0] * (self.dimensions - 1) for _ in texts]


class Reranker:
    def __init__(self, model):
        self.model = model

    async def warm(self):
        return True

    async def scores(self, query, documents):
        return [0.0] * len(documents)


@pytest.fixture
def controlled_models(monkeypatch):
    async def build(settings):
        return Embedder(settings)

    monkeypatch.setattr(eval_memory, "build_embedder", build)
    monkeypatch.setattr(eval_memory, "CrossEncoderReranker", Reranker)


async def add_sentinel(settings):
    db = Database(settings.database_url)
    row = next(m for m in load_suite().materialize(uuid4()).values() if m.superseded_by is None)
    try:
        async with db.session() as session:
            await MemoryRepository(session, row.scope).add([row])
            await session.commit()
    finally:
        await db.dispose()
    return row


async def assert_only_sentinel(settings, sentinel):
    db = Database(settings.database_url)
    try:
        async with db.session() as session:
            assert (await session.execute(text("SELECT id FROM memories"))).scalars().all() == [
                sentinel.id
            ]
    finally:
        await db.dispose()


async def test_command_writes_machine_and_readable_results_and_cleans_own_rows(
    database: Settings,
    controlled_models,
    tmp_path,
):
    sentinel = await add_sentinel(database)
    output = tmp_path / "results.json"
    report = await eval_memory.run(
        database, split="dev", answer_mode="off", output=output, recordings=tmp_path / "recordings"
    )
    decoded = json.loads(output.read_text())
    assert decoded["fixture_manifest"] == report["fixture_manifest"]
    assert set(decoded["variants"]) == {"full", "cosine-only", "no-rerank"}
    assert decoded["answer_ledger"] == []
    assert decoded["semantic_judge"]["accuracy"] is None
    assert "n/a" in output.with_suffix(".md").read_text()
    for row in decoded["variants"].values():
        assert row["visibility_violations"] == 0
        assert row["unique_retrievals"] == 8
        assert row["ranking"]["count"] == 8
        assert row["median_context_tokens_estimate"] > 1
        assert row["dimensions"]["extraction"]["scored"] == 0
    await assert_only_sentinel(database, sentinel)


async def test_failed_measurement_preserves_previous_report_and_unrelated_run(
    database: Settings,
    controlled_models,
    monkeypatch,
    tmp_path,
):
    sentinel = await add_sentinel(database)

    async def fail(*args, **kwargs):
        raise RuntimeError("injected measurement failure")

    monkeypatch.setattr(eval_memory, "evaluate_variant", fail)
    output = tmp_path / "previous.json"
    output.write_text("previous valid result")
    with pytest.raises(RuntimeError, match="injected"):
        await eval_memory.run(
            database,
            split="dev",
            answer_mode="off",
            output=output,
            recordings=tmp_path / "recordings",
        )
    assert output.read_text() == "previous valid result"
    assert not output.with_suffix(".md").exists()
    await assert_only_sentinel(database, sentinel)


async def test_real_models_replay_matching_answers_and_report_context_drift(
    database: Settings,
    tmp_path,
):
    # These are recorded outputs, not gold answers or a semantic judge. This test
    # verifies the free end-to-end runner; it asserts no quality thresholds.
    settings = database.model_copy(
        update={
            "llm_provider_override": "google",
            "google_api_key": None,
            "groq_api_key": None,
        }
    )
    report = await eval_memory.run(
        settings,
        split="test",
        answer_mode="replay_only",
        output=tmp_path / "replayed.json",
        recordings=Path("tests/evals/fixtures/memory_answers"),
    )
    # Fresh model rankings may differ by CPU/runtime. Matching prompts replay;
    # changed prompts stay unscored rather than getting an unrelated answer.
    assert report["frozen_answer_baseline_validated"]
    assert len(report["answer_ledger"]) == 126
    assert (
        sum(e["cache_hit"] for e in report["answer_ledger"])
        + sum(r["replay_context_drift_count"] for r in report["variants"].values())
        == 126
    )
    assert all(e["cache_hit"] or e["outcome"] == "cache_miss" for e in report["answer_ledger"])
    assert all(e["attempts"] == 0 for e in report["answer_ledger"])
    assert report["answer_cost_usd"] == 0
    for row in report["variants"].values():
        assert row["unique_retrievals"] == 42
        assert row["ranking"]["count"] == 32
        assert (
            sum(d["scored"] for d in row["dimensions"].values()) + row["replay_context_drift_count"]
            == 42
        )
        for dimension in row["dimensions"].values():
            if dimension["scored"] != dimension["count"]:
                assert dimension["exact_accuracy"] is None

        assert row["visibility_violations"] == 0
    db = Database(database.database_url)
    try:
        async with db.session() as session:
            assert (await session.execute(text("SELECT count(*) FROM memories"))).scalar_one() == 0
    finally:
        await db.dispose()


async def test_numerical_ranking_drift_keeps_real_replay_offline_and_scores_unavailable(
    database: Settings,
    controlled_models,
    tmp_path,
):
    # Deliberately different numeric models reproduce changed-request keys.
    # All original frozen requests are validated before fresh evaluation.
    settings = database.model_copy(
        update={
            "llm_provider_override": "google",
            "google_api_key": None,
            "groq_api_key": None,
        }
    )
    report = await eval_memory.run(
        settings,
        split="test",
        answer_mode="replay_only",
        output=tmp_path / "drift.json",
        recordings=Path("tests/evals/fixtures/memory_answers"),
    )
    drift = sum(row["replay_context_drift_count"] for row in report["variants"].values())
    assert drift > 0
    assert report["frozen_answer_baseline_validated"]
    assert sum(e["cache_hit"] for e in report["answer_ledger"]) + drift == 126
    assert all(e["attempts"] == 0 for e in report["answer_ledger"])
    assert report["answer_cost_usd"] == 0
    assert (
        sum(
            e["input_tokens"] + e["output_tokens"]
            for e in report["answer_ledger"]
            if not e["cache_hit"]
        )
        == 0
    )
    assert "unrecorded contexts" in (tmp_path / "drift.md").read_text()
    for row in report["variants"].values():
        assert row["ranking"]["count"] == 32
        assert row["visibility_violations"] == 0
        for dimension in row["dimensions"].values():
            if dimension["scored"] < dimension["count"]:
                assert dimension["exact_accuracy"] is None
