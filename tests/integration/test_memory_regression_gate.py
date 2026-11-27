"""A deliberately empty retriever must fail the real Postgres/CLI regression path."""

import json

import pytest
from scripts import check_memory_regression, eval_memory

from tests.integration.test_memory_eval_runner import Embedder, Reranker

pytestmark = pytest.mark.integration


async def test_broken_retriever_fails_gate_without_rewriting_baseline(
    database, monkeypatch, tmp_path
):
    async def build(settings):
        return Embedder(settings)

    class EmptyRetriever:
        async def retrieve(self, request):
            return []

    original = eval_memory.build_variant

    def broken(variant, *args, **kwargs):
        return EmptyRetriever() if variant == "full" else original(variant, *args, **kwargs)

    monkeypatch.setattr(eval_memory, "build_embedder", build)
    monkeypatch.setattr(eval_memory, "CrossEncoderReranker", Reranker)
    monkeypatch.setattr(eval_memory, "build_variant", broken)
    baseline_path = check_memory_regression.BASELINE
    before = baseline_path.read_bytes()
    result = await check_memory_regression.run(database, output=tmp_path / "gate")
    assert result["passed"] is False and result["status"] == "failed"
    assert any("full.precision_at_5" in f and "drop >3" in f for f in result["failures"])
    assert result["snapshot"]["ranking"]["full"]["precision_at_5"]["value"] == 0
    assert result["snapshot"]["ranking"]["full"]["recall_at_10"]["value"] == 0
    assert baseline_path.read_bytes() == before
    assert not json.loads((tmp_path / "gate/gate.json").read_text())["passed"]
