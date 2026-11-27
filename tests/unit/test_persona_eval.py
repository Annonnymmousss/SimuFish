"""Known outcomes for statistical diagnostics and judge refusal controls."""

from __future__ import annotations

import pytest
from app.domain.persona_eval import (
    adjusted_rand,
    distribution,
    holm,
    js_distance,
    medoid_clusters,
    omnibus,
    paired_permutation,
)
from pydantic import ValidationError

from tests.evals.persona_judge import Grade, control_id, controls, validate_controls


def test_distances_have_known_limits() -> None:
    assert js_distance([1, 0], [1, 0]) == 0
    assert js_distance([1, 0], [0, 1]) == 1
    assert js_distance([0.2, 0.8], [0.8, 0.2]) == js_distance([0.8, 0.2], [0.2, 0.8])
    assert distribution(["buy", "wait", "buy"], ["wait", "buy"]) == [1 / 3, 2 / 3]


@pytest.mark.parametrize(
    "a,b",
    [
        ([float("nan"), 0], [1, 0]),
        ([float("inf"), 0], [1, 0]),
        ([-0.5, 1.5], [0, 1]),
        ([1], [0.5, 0.5]),
        ([0, 0], [0, 1]),
        ([], []),
    ],
)
def test_invalid_distributions_are_refused(a: list[float], b: list[float]) -> None:
    with pytest.raises(ValueError):
        js_distance(a, b)


def test_matched_permutation_is_reproducible_and_not_a_zero_p_value() -> None:
    a = ["buy"] * 8
    b = ["wait"] * 8
    result = paired_permutation(a, b, ["buy", "wait"], draws=999)
    assert result == paired_permutation(a, b, ["buy", "wait"], draws=999)
    assert result["exact"] and result["draws"] == 256
    assert result["p"] == 2 / 256
    assert paired_permutation(a, a, ["buy", "wait"], draws=99)["p"] == 1
    with pytest.raises(ValueError):
        paired_permutation(a, b[:-1], ["buy", "wait"])


def test_holm_stops_after_first_nonrejection() -> None:
    assert holm([0.01, 0.04, 0.045]) == [True, False, False]
    assert holm([0.05, 0.001, 0.02]) == [True, True, True]
    with pytest.raises(ValueError):
        holm([float("nan")])


def test_omnibus_preserves_scenario_difficulty() -> None:
    rows = [["buy", "wait"] * 4 for _ in range(4)]
    assert omnibus(rows, ["buy", "wait"], draws=99)["p"] == 1
    separated = [["buy"] * 8, ["buy"] * 8, ["wait"] * 8, ["wait"] * 8]
    result = omnibus(separated, ["buy", "wait"], draws=199)
    assert result["js_divergence"] == 1
    assert 0 < result["p"] < 0.05
    with pytest.raises(ValueError):
        omnibus([["buy"], ["wait", "buy"]], ["buy", "wait"])


def test_clusters_and_ari_ignore_label_spelling() -> None:
    c = medoid_clusters([[1, 0], [1, 0], [0, 1], [0, 1]], k=2)
    assert c["groups"] == [[0, 1], [2, 3]]
    assert c["medoids"] == [0, 2]
    assert adjusted_rand(["a", "a", "b", "b"], c["assignments"]) == 1
    assert adjusted_rand(["a", "a", "b", "b"], [0, 1, 0, 1]) == pytest.approx(-0.5)
    with pytest.raises(ValueError):
        medoid_clusters([[1, 0]], k=2)


def test_judge_controls_do_not_leak_labels_or_admission_status() -> None:
    cards = controls()
    assert len(cards) == 10 and len({c["id"] for c in cards}) == 10
    assert all(c["admitted"] for c in cards)
    assert all(set(c) == {"id", "profile", "facts", "risk", "action", "admitted"} for c in cards)
    assert all("sound" not in c["id"] and "expected" not in c for c in cards)
    assert {c["profile"]["archetype"] for c in cards} == {
        "investor",
        "regulator",
        "influencer",
        "journalist",
        "customer_smb",
    }


def test_judge_gate_refuses_constant_optimism_and_position_instability() -> None:
    first = [
        Grade(
            id=control_id(i, s),
            assessment="The facts support this assessment.",
            score=5 if s else 1,
        )
        for i in range(5)
        for s in (True, False)
    ]
    assert validate_controls(first, first)["passed"]
    all_positive = [g.model_copy(update={"score": 5}) for g in first]
    assert not validate_controls(all_positive, all_positive)["passed"]
    reverse = [g.model_copy(update={"score": 6 - g.score}) for g in first]
    assert not validate_controls(first, reverse)["passed"]
    with pytest.raises(ValueError):
        validate_controls(first[:-1], first)


@pytest.mark.parametrize("score", [True, 0, 6, 4.5, "5"])
def test_judge_scores_are_bounded_strict_integers(score: object) -> None:
    with pytest.raises(ValidationError):
        Grade.model_validate({"id": "a", "assessment": "A sufficient assessment.", "score": score})
