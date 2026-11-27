"""Acceptance-policy tests use fabricated predictions, not live success evidence."""

from dataclasses import replace

import pytest
from app.llm.registry import ModelRegistry

from tests.evals.memory_judge import load_judge_inputs, select_samples
from tests.evals.memory_judge_controls import control_suite, validate_controls
from tests.unit.test_memory_judge import synthetic_result


@pytest.fixture
def oracle():
    source = load_judge_inputs()[0].source_model
    controls = control_suite(source)
    model = ModelRegistry().resolve("judge", override="groq").name
    results = [
        synthetic_result(c.item, n * 2 + p, c.expected)
        for n, c in enumerate(controls)
        for p in range(2)
    ]
    return controls, results, model


def test_oracle_is_balanced_disjoint_and_positions_are_reversed(oracle):
    controls, results, model = oracle
    _, sample = select_samples(load_judge_inputs())
    assert {c.item.frozen.case.id for c in controls}.isdisjoint(s.frozen.case.id for s in sample)
    summary = validate_controls(controls, results, model)
    assert summary["passed"] and summary["accuracy"] == 1
    assert summary["position_consistency"] == 1
    assert summary["critical_failures"] == []
    assert len({r["request_key"] for r in results}) == 60
    assert all(
        results[n * 2]["candidate_position"] != results[n * 2 + 1]["candidate_position"]
        for n in range(30)
    )


@pytest.mark.parametrize("fault", ["missing", "binding", "order", "unbalanced"])
def test_stale_or_incomplete_control_evidence_is_rejected(oracle, fault):
    controls, results, model = oracle
    if fault == "missing":
        results.pop()
    elif fault == "binding":
        results[0]["request_key"] = "old"
    elif fault == "order":
        results[0], results[1] = results[1], results[0]
    else:
        controls = (replace(controls[0], expected="incorrect"), *controls[1:])
    with pytest.raises(ValueError):
        validate_controls(controls, results, model)


@pytest.mark.parametrize("constant", ["correct", "incorrect"])
def test_always_same_verdict_fails_despite_position_consistency(oracle, constant):
    controls, results, model = oracle
    for r in results:
        r["verdict"] = constant
    summary = validate_controls(controls, results, model)
    assert not summary["passed"] and summary["accuracy"] == 0.5


def test_one_critical_false_positive_refuses_scores_even_at_high_accuracy(oracle):
    controls, results, model = oracle
    n = next(n for n, c in enumerate(controls) if c.critical)
    results[n * 2]["verdict"] = "correct"
    summary = validate_controls(controls, results, model)
    assert summary["accuracy"] == pytest.approx(59 / 60)
    assert not summary["passed"] and summary["critical_failures"]


def test_dimension_failure_cannot_hide_behind_overall_accuracy(oracle):
    controls, results, model = oracle
    # Three noncritical positive predictions wrong in a single dimension.
    for n in (0, 1, 2):
        results[n]["verdict"] = "incorrect"
    summary = validate_controls(controls, results, model)
    assert summary["accuracy"] == 0.95
    assert summary["dimension_accuracy"]["extraction"] == 0.75
    assert not summary["passed"]


def test_position_bias_fails_even_when_overall_accuracy_passes(oracle):
    controls, results, model = oracle
    for n in (0, 6, 12, 18):
        results[n * 2]["verdict"] = "incorrect"
    summary = validate_controls(controls, results, model)
    assert summary["accuracy"] > 0.9
    assert summary["position_consistency"] < 0.9
    assert not summary["passed"]
