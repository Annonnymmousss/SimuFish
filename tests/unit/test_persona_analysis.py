"""Synthetic negative controls for the population report, never live evidence."""

from copy import deepcopy

import pytest
from app.agents.prompts import PromptRegistry

from tests.evals.persona_analysis import analyze, decision_payload, render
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
                "after": BASE_CORE,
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
                    "risk_tolerance": tolerance,
                    "profile": {
                        **next(p for p in profiles() if p.archetype == "investor").model_dump(
                            mode="json"
                        ),
                        "traits": {"risk_tolerance": tolerance, "patience": 0},
                    },
                    "rounds": [
                        {"action": {"action": "wait"}, "accepted": True, "source": "model"}
                        for _ in range(5)
                    ],
                    "balances": {"budget": 120},
                }
                for tolerance in (0.05, 0.95)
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


@pytest.mark.parametrize("confound", ["packing", "core", "trait"])
def test_comparison_confounds_are_rejected(confound):
    report = all_wait_report()
    if confound == "packing":
        report["stages"]["decisions"][1]["core"] = "different standing goals"
    elif confound == "core":
        report["stages"]["reflection"][0]["unchanged_core_repeat"]["facts"] = "different facts"
    else:
        report["stages"]["smoke"][1]["profile"]["goals"] = ["different goal"]
    with pytest.raises(ValueError, match="changed"):
        analyze(report)


def test_framing_cannot_turn_a_provider_failure_into_behavioral_improvement():
    report = all_wait_report()
    neutral = next(
        s
        for s in report["stages"]["decisions"]
        if s["archetype"] == "influencer"
        and s["arm"] == "source_aware"
        and s["case"] == "unverified_claim"
    )
    framed = {**deepcopy(neutral), "arm": "framed"}
    neutral["source"] = "provider_error"
    report["stages"]["framing"] = [framed]
    result = analyze(report)
    assert not result["framing_ablation"][0]["comparable"]
    assert result["framing_ablation"][0]["neutral_source"] == "provider_error"


def test_core_effect_counts_amount_changes_without_counting_prose_changes():
    report = all_wait_report()
    entry = next(r for r in report["stages"]["reflection"] if r["agent_id"] == "investor_1")
    before = next(
        s
        for s in report["stages"]["decisions"]
        if s["agent_id"] == "investor_1"
        and s["case"] == "mixed_tradeoff"
        and s["arm"] == "source_aware"
    )
    before["action"] = {"action": "invest", "amount": "20.00", "reason": "Verified opportunity"}
    before["intent"] = "commit"
    entry["sample"] = deepcopy(before)
    entry["sample"]["action"]["amount"] = "40.00"
    entry["unchanged_core_repeat"] = deepcopy(before)
    entry["unchanged_core_repeat"]["action"]["reason"] = "Same facts in different words"
    result = analyze(report)["reflection"]
    assert result["changed_actions"] == 0
    assert result["changed_payloads"] == 1
    assert result["repeat_payload_changes"] == 0


def test_money_formatting_is_not_a_decision_change():
    assert decision_payload({"action": "invest", "amount": "20"}) == decision_payload(
        {"action": "invest", "amount": "20.00", "reason": "Rephrased"}
    )


def test_partial_report_requires_complete_measurements_and_cannot_verify_smoke():
    report = all_wait_report()
    report["stages"].pop("smoke")
    with pytest.raises(ValueError, match="incomplete"):
        analyze(report)
    result = analyze(report, allow_pending_smoke=True)
    assert not result["smoke"]["verified"] and not result["smoke"]["passed"]
    assert result["smoke"]["investments"] is None
    report["analysis"] = result
    assert "unverified" in render(report)
    report["stages"]["reflection"].pop()
    with pytest.raises(ValueError, match="incomplete"):
        analyze(report, allow_pending_smoke=True)
