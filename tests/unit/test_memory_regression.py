"""Frozen baselines never hide missing data, score drops or changed contracts."""

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from scripts.memory_trends import History, append_history

from tests.evals.memory_judge import DIMENSIONS
from tests.evals.memory_regression import (
    METRICS,
    VARIANTS,
    Baseline,
    Rate,
    compare,
    load_baseline,
    snapshot,
)


@pytest.fixture
def baseline():
    return load_baseline()


@pytest.mark.parametrize("metric", METRICS)
@pytest.mark.parametrize("variant", VARIANTS)
def test_any_ranking_metric_drop_over_three_points_fails(baseline, variant, metric):
    current = baseline.snapshot.model_copy(deep=True)
    old = current.ranking[variant][metric]
    current.ranking[variant][metric] = Rate(value=old.value - 0.031, count=old.count)
    assert any(f"{variant}.{metric}" in f for f in compare(current, baseline))


@pytest.mark.parametrize("dimension", DIMENSIONS)
def test_each_ability_dimension_is_gated(baseline, dimension):
    current = baseline.snapshot.model_copy(deep=True)
    old = current.dimensions[dimension]
    current.dimensions[dimension] = Rate(value=old.value - 0.031, count=old.count)
    assert any(dimension in f for f in compare(current, baseline))


def test_exactly_three_points_is_allowed_and_increases_pass(baseline):
    current = baseline.snapshot.model_copy(deep=True)
    old = current.ranking["full"]["precision_at_5"]
    current.ranking["full"]["precision_at_5"] = Rate(value=old.value - 0.03, count=old.count)
    assert compare(current, baseline) == []
    current.ranking["full"]["precision_at_5"] = Rate(value=1, count=old.count)
    assert compare(current, baseline) == []


@pytest.mark.parametrize(
    "fault", ["contract", "missing_dimension", "missing_variant", "missing_metric"]
)
def test_contract_and_incomplete_denominators_cannot_pass(baseline, fault):
    current = baseline.snapshot.model_copy(deep=True)
    if fault == "contract":
        current.contract["oracle_sha256"] = "changed"
    elif fault == "missing_dimension":
        current.dimensions.pop("temporal")
    elif fault == "missing_variant":
        current.ranking.pop("cosine-only")
    else:
        current.ranking["full"].pop("mrr")
    with pytest.raises(ValueError):
        compare(current, baseline)


def test_coverage_change_and_context_overflow_fail(baseline):
    current = baseline.snapshot.model_copy(deep=True)
    old = current.dimensions["temporal"]
    current.dimensions["temporal"] = Rate(value=old.value, count=1)
    current.context_medians["full"] = 901
    failures = compare(current, baseline)
    assert any("coverage changed" in f for f in failures)
    assert any(">900" in f for f in failures)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), None, -0.1, 1.1])
def test_nonfinite_or_missing_scores_are_not_accepted(value):
    with pytest.raises(ValidationError):
        Rate(value=value, count=2)


def test_policy_cannot_be_weakened_in_baseline_file(baseline):
    data = baseline.model_dump()
    data["max_drop"] = 0.04
    with pytest.raises(ValidationError):
        Baseline.model_validate(data)


@pytest.fixture
def reports():
    directory = Path("docs/results/memory-regression-baseline")
    return (
        json.loads((directory / "retrieval.json").read_text()),
        json.loads((directory / "judge.json").read_text()),
    )


@pytest.mark.parametrize(
    "fault",
    [
        "truncated_probes",
        "forbidden",
        "ranking_aggregate",
        "judge_aggregate",
        "sample_binding",
        "control_gate",
    ],
)
def test_corrupt_report_evidence_refuses_snapshot(reports, fault):
    retrieval, judge = copy.deepcopy(reports)
    if fault == "truncated_probes":
        retrieval["variants"]["full"]["probes"].pop()
    elif fault == "forbidden":
        retrieval["variants"]["full"]["probes"][0]["forbidden_hits"] = ["secret"]
    elif fault == "ranking_aggregate":
        retrieval["variants"]["full"]["ranking"]["recall_at_10"] = 0.5
    elif fault == "judge_aggregate":
        judge["dimensions"]["temporal"]["accuracy"] = 1
    elif fault == "sample_binding":
        judge["sample"][0]["input_sha256"] = "changed"
    else:
        judge["control_validation"]["passed"] = False
    with pytest.raises(ValueError):
        snapshot(retrieval, judge)


def test_history_preserves_actual_runs_and_failed_points(tmp_path, baseline):
    path = tmp_path / "trend.json"
    append_history(path, baseline.snapshot, True)
    second = baseline.snapshot.model_copy(update={"created_at": "2026-11-27T23:00:00+00:00"})
    append_history(path, second, False)
    history = History.model_validate_json(path.read_text())
    assert len(history.entries) == 2 and not history.entries[1].passed
    assert "FAIL" in path.with_suffix(".md").read_text()
    assert "<svg" in path.with_suffix(".svg").read_text()
    with pytest.raises(ValueError, match="duplicate"):
        append_history(path, second, True)
    assert len(History.model_validate_json(path.read_text()).entries) == 2
