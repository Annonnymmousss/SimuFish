"""Replay judge responses offline; recordings alone are not human calibration."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path

from app.agents.middleware import LLMPipeline
from app.agents.structured import extract_json
from app.core.config import Settings
from app.llm.cache import FileCacheStore, cache_key
from app.llm.ledger import InMemoryLedger
from app.llm.pool import ProviderPool
from app.llm.router import ModelRouter

from tests.evals.memory_judge import (
    JudgeVerdict,
    judge_request,
    load_judge_inputs,
    require_different_family,
    select_samples,
)


async def test_failed_live_attempt_replays_without_credentials():
    directory = Path("tests/evals/fixtures/memory_judge_900_attempt")
    settings = Settings(
        llm_mode="replay_only",
        llm_provider_override="groq",
        llm_failover=False,
        google_api_key=None,
        groq_api_key=None,
    )
    pool = ProviderPool(settings)
    spec = pool.registry.resolve("judge", override="groq")
    ledger = InMemoryLedger()
    pipeline = LLMPipeline(
        ModelRouter(settings, pool, cache_store=FileCacheStore(directory), ledger=ledger)
    )
    calibration, _ = select_samples(load_judge_inputs())
    seen = set()
    truncated = 0
    for n, item in enumerate(calibration):
        request, _ = judge_request(item, n)
        # Historical failed run had a smaller output budget. Its cache must not
        # satisfy the current 2048-token request or unlock any score.
        request = replace(request, max_output_tokens=900)
        path = directory / f"{cache_key(spec, request)[:16]}.json"
        if not path.exists():
            continue
        require_different_family(item.source_model, spec.name)
        response = await pipeline.complete("judge", request)
        assert response.metadata["cache_hit"]
        assert response.model == spec.name
        assert response.text == json.loads(path.read_text())["response"]["text"]
        if response.truncated:
            truncated += 1
        else:
            JudgeVerdict.model_validate_json(extract_json(response.text))
        seen.add(path)
    assert (
        seen == set(await asyncio.to_thread(lambda: list(directory.glob("*.json"))))
        and len(seen) == 20
    )
    assert truncated == 1
    assert all(e.cache_hit and e.billable_tokens == 0 and e.cost_usd == 0 for e in ledger.entries)


async def test_current_calibration_replays_and_refuses_unreviewed_labels(tmp_path):
    from scripts.eval_memory_judge import run

    from tests.evals.memory_judge import HumanAnnotation, HumanLabels

    calibration, _ = select_samples(load_judge_inputs())
    # Deliberately pending synthetic review. This test remains independent of
    # whether the real human review file is completed later.
    labels = HumanLabels(
        annotations=tuple(
            HumanAnnotation(id=item.id, input_sha256=item.fingerprint) for item in calibration
        )
    )
    labels_path = tmp_path / "labels.yaml"
    labels_path.write_text(labels.model_dump_json())  # JSON is also valid YAML.
    output = tmp_path / "report.json"
    report = await run(
        Settings(google_api_key=None, groq_api_key=None),
        validation="human",
        labels_path=labels_path,
        output=output,
    )
    assert report["status"] == "scores_refused" and report["kappa"] is None
    assert "review is pending" in report["reason"]
    assert len(report["calibration"]) == 30
    assert {r["id"] for r in report["calibration"]} == {i.id for i in calibration}
    assert all(r["cache_hit"] for r in report["calibration"])
    assert report["sample"] == []
    assert report["costs"]["calibration"]["calls"] == 30
    assert report["costs"]["calibration"]["cache_hits"] == 30
    assert report["costs"]["calibration"]["billable_tokens"] == 0
    assert report["costs"]["calibration"]["cost_usd"] == 0
    assert report["costs"]["sample"]["calls"] == 0
    assert all(d["accuracy"] is None for d in report["dimensions"].values())
    assert json.loads(output.read_text()) == report


async def test_constructed_validation_and_sample_replay_without_credentials(tmp_path):
    from scripts.eval_memory_judge import run

    report = await run(
        Settings(google_api_key=None, groq_api_key=None),
        output=tmp_path / "validation.json",
    )
    assert report["status"] == "validated_sample"
    assert report["validation_method"] == "controls" and report["kappa"] is None
    assert "human_review" not in report
    assert report["control_validation"]["passed"]
    assert report["control_validation"]["oracle_sha256"]
    assert len(report["calibration"]) == 60 and len(report["sample"]) == 10
    assert all(r["cache_hit"] for r in report["calibration"] + report["sample"])
    assert report["costs"]["calibration"]["calls"] == 60
    assert report["costs"]["sample"]["calls"] == 10
    for cost in report["costs"].values():
        assert cost["billable_tokens"] == cost["cost_usd"] == 0
        assert cost["cache_hits"] == cost["calls"]
    assert all(d["count"] == 2 and d["accuracy"] is not None for d in report["dimensions"].values())
    assert {r["id"] for r in report["sample"]}.isdisjoint(r["id"] for r in report["calibration"])
