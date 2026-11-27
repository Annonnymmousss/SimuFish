"""Synthetic negative controls for the population report, never live evidence."""

from copy import deepcopy

import pytest
from app.agents.prompts import PromptRegistry

from tests.evals.persona_analysis import analyze, render
from tests.evals.persona_benchmark import BASE_CORE, CASES, packing_snapshot, profiles


def all_wait_report():
    samples = [
        {
            "agent_id": p.agent_id,
            "archetype": p.archetype,
            "case": c.id,
            "arm": arm,
            "direction": c.direction,
            "facts": c.facts,
            "profile": p.model_dump(mode="json"),
            "core": BASE_CORE,
            "packing": packing_snapshot(p, c, core=BASE_CORE, source_aware=arm == "source_aware"),
            "source": "model",
            "admitted": True,
            "action": {"action": "wait"},
            "intent": "defer",
            "risk": {"wait": 0, "trial": 0.05},
        }
        for p in profiles()
        for c in CASES
        for arm in ("baseline", "source_aware")
    ]
    # A provider's safe wait must be visible operationally, not scored as preference.
    samples[0]["source"] = "provider_error"
    reflection = []
    for p in profiles():
        item = next(
            s
            for s in samples
            if s["agent_id"] == p.agent_id
            and s["case"] == "mixed_tradeoff"
            and s["arm"] == "source_aware"
        )
        reflection.append(
            {
                "agent_id": p.agent_id,
                "before": BASE_CORE,
                "changed": False,
                "sample": deepcopy(item),
                "unchanged_core_repeat": deepcopy(item),
            }
        )
    return {
        "manifest": {"sha256": "synthetic"},
        "costs": {},
        "stages": {
            "decisions": samples,
            "reflection": reflection,
            "framing": [],
            "smoke": [
                {
                    "rounds": [
                        {"action": {"action": "wait"}, "accepted": True, "source": "model"}
                        for _ in range(5)
                    ],
                    "balances": {"budget": 120},
                }
                for _ in range(2)
            ],
            "judge": {
                "prompt_version": PromptRegistry().get("judge.persona_adherence").version,
                "calibration": {"passed": True},
                "grades": [{"id": f"sample_{i:03}", "score": 3} for i in range(100)],
            },
        },
    }


def test_uniform_safe_waits_cannot_pass_population_quality_gates():
    report = all_wait_report()
    report["analysis"] = result = analyze(report)
    assert result["arms"]["baseline"]["valid_model_responses"] == 49
    assert result["arms"]["source_aware"]["valid_model_responses"] == 50
    assert result["arms"]["baseline"]["wait_rate_valid"] == 1
    assert result["arms"]["source_aware"]["rating_counts"] == {}
    assert not result["adherence_target_met"] and not result["all_10_pairwise_distinct"]
    assert not result["smoke"]["passed"]
    assert result["reflection"]["changed_actions"] == 0
    assert all(d["holm_rejected_pairs"] == 0 for d in result["distinctiveness"].values())
    assert "49/50" in render(report)


def test_partial_cohort_and_stale_judge_are_refused():
    report = all_wait_report()
    report["stages"]["judge"]["prompt_version"] = "old"
    with pytest.raises(ValueError, match="outdated rubric"):
        analyze(report)
    report["stages"]["decisions"].pop()
    with pytest.raises(ValueError, match="100 paired"):
        analyze(report)
