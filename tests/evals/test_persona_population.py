"""Replay available population observations; an unfinished study is not a passing gate."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.llm.cache import FileCacheStore
from app.llm.errors import CacheMissError
from app.llm.ledger import InMemoryLedger
from app.llm.pool import ProviderPool
from app.llm.router import ModelRouter
from scripts.eval_personas import OUTPUT, RECORDINGS, manifest, run_stage

from tests.evals.persona_benchmark import CASES, profiles, sample
from tests.evals.persona_judge import evaluate_judge
from tests.evals.persona_outcomes import AvailabilityOutcomes


@pytest.fixture
def offline_population(monkeypatch: pytest.MonkeyPatch) -> LLMPipeline:
    settings = Settings().model_copy(
        update={
            "llm_mode": "replay_only",
            "llm_failover": False,
            "llm_provider_override": None,
            "google_api_key": None,
            "groq_api_key": None,
        }
    )

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("population replay must never construct a provider")

    monkeypatch.setattr(ProviderPool, "provider", forbidden)
    return LLMPipeline(
        ModelRouter(settings, ProviderPool(settings), cache_store=FileCacheStore(RECORDINGS))
    )


async def test_available_population_observations_replay_without_credentials(
    offline_population: LLMPipeline, tmp_path: Path
) -> None:
    report = json.loads(OUTPUT.read_text())
    assert report["manifest"] == manifest()
    # This assertion records coverage, not success at the population quality gates.
    assert len(report["stages"]["decisions"]) >= 35
    outcomes_path = tmp_path / "availability.json"
    outcomes_path.write_bytes((RECORDINGS / "availability-outcomes.json").read_bytes())
    outcomes = AvailabilityOutcomes(outcomes_path, report["manifest"]["sha256"])
    roster = profiles()
    for expected in report["stages"]["decisions"]:
        profile = next(p for p in roster if p.agent_id == expected["agent_id"])
        case = next(c for c in CASES if c.id == expected["case"])
        actual = await outcomes.one(
            offline_population,
            profile,
            case,
            roster,
            framed=False,
            source_aware=expected["arm"] == "source_aware",
        )
        assert actual == expected
    assert outcomes.replayed == sum(
        item["source"] == "provider_error" for item in report["stages"]["decisions"]
    )  # Unusable completions have no response to cache.
    ledger = offline_population.router.ledger
    assert isinstance(ledger, InMemoryLedger)
    assert ledger.entries and all(e.cache_hit and e.billable_tokens == 0 for e in ledger.entries)


async def test_recorded_corroboration_fix_enables_grounded_review(
    offline_population: LLMPipeline,
) -> None:
    roster = profiles()
    profile = next(p for p in roster if p.archetype == "influencer")
    before = await sample(
        offline_population, profile, CASES[0], roster, framed=False, source_aware=False
    )
    after = await sample(
        offline_population, profile, CASES[0], roster, framed=False, source_aware=True
    )
    assert before["packing"]["minimum_sources"] == 2
    assert len(before["packing"]["credible_sources"]) == 1
    assert before["action"]["action"] == "wait"
    assert len(after["packing"]["credible_sources"]) == 2
    assert after["source"] in {"model", "repair"}
    assert after["action"]["action"] == "review" and after["action"]["rating"] == 5
    assert len(after["evidence_ids"]) == 2 and after["admitted"]


async def test_current_judge_controls_replay_in_both_orders(
    offline_population: LLMPipeline,
) -> None:
    result = await evaluate_judge(offline_population, [])
    assert result["calibration"]["passed"]
    assert result["calibration"]["accuracy"] == 1
    assert result["calibration"]["position_consistency"] == 1
    assert result["grades"] == []  # Calibration is not population adherence.


async def test_incomplete_replay_stops_and_saves_progress_without_scoring(
    offline_population: LLMPipeline, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recordings = tmp_path / "recordings"
    shutil.copytree(RECORDINGS, recordings)
    output = tmp_path / "report.json"
    original = AvailabilityOutcomes.one
    calls = 0

    async def interrupted(self: AvailabilityOutcomes, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise CacheMissError("intentionally absent second recording")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AvailabilityOutcomes, "one", interrupted)
    with pytest.raises(CacheMissError):
        await run_stage("decisions", output=output, recordings=recordings)
    report = json.loads(output.read_text())
    assert report["status"] == "incomplete" and "analysis" not in report
    assert len(report["stages"]["decisions"]) == 1
    assert report["error"]["type"] == "CacheMissError"
    assert report["costs"]["decisions"]["billable_tokens"] == 0
    assert "study incomplete" in output.with_suffix(".md").read_text()


def test_saved_population_metrics_reproduce_without_promoting_pending_smoke() -> None:
    from tests.evals.persona_analysis import analyze

    report = json.loads(OUTPUT.read_text())
    assert len(report["stages"]["decisions"]) == 100
    assert len(report["stages"]["reflection"]) == 10
    assert json.loads(json.dumps(analyze(report, allow_pending_smoke=True))) == report["analysis"]
    assert report["analysis"]["adherence_target_met"]
    if not report["analysis"]["smoke"]["verified"]:
        assert report["status"] == "partial_report"
        with pytest.raises(ValueError, match="incomplete"):
            analyze(report)
