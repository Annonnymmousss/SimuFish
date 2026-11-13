"""Hand-worked scores: sparse labels, duplicate ranks and answer abstention."""

import math

import pytest

from tests.evals.memory_cases import load_suite
from tests.evals.memory_metrics import (
    exact_answer_correct,
    mean_rankings,
    percentile,
    ranking_score,
)


def test_standard_precision_sparse_ceiling_and_mrr():
    score = ranking_score(["x", "b", "a"], {"a": 2, "b": 1})
    assert score is not None
    assert score.precision_at_5 == 0.4
    assert score.precision_at_5_ceiling == 0.4
    assert score.recall_at_10 == 1
    assert score.mrr == 0.5
    assert score.ndcg_at_10 == pytest.approx((1 / math.log2(3) + 3 / 2) / (3 + 1 / math.log2(3)))


def test_duplicate_ranks_do_not_inflate_scores():
    score = ranking_score(["a"] * 10, {"a": 2})
    assert score is not None
    assert score.precision_at_5 == 0.2
    assert score.recall_at_10 == score.ndcg_at_10 == score.mrr == 1


def test_missing_slots_are_misses():
    score = ranking_score([], {"a": 2})
    assert score is not None
    assert score.precision_at_5 == score.recall_at_10 == score.ndcg_at_10 == score.mrr == 0


def test_empty_gold_is_not_a_perfect_ranking():
    assert ranking_score([], {}) is None
    assert ranking_score(["irrelevant"], {}) is None
    assert mean_rankings([])["precision_at_5"] is None
    assert mean_rankings([])["count"] == 0


def test_macro_mean_does_not_reweight_by_gold_count():
    one = ranking_score(["a"], {"a": 2})
    two = ranking_score([], {"b": 2, "c": 2})
    assert one is not None and two is not None
    assert mean_rankings([one, two])["recall_at_10"] == 0.5


@pytest.mark.parametrize(
    "values,p,expected",
    [
        ([1.0], 0.95, 1.0),
        (list(range(1, 21)), 0.95, 19),
        ([3.0, 1.0, 2.0], 1.0, 3.0),
        ([1.0, 2.0], 0.01, 1.0),
    ],
)
def test_nearest_rank_percentile(values, p, expected):
    assert percentile(values, p) == expected


@pytest.mark.parametrize("values,p", [([], 0.95), ([1.0], 0), ([1.0], 1.1)])
def test_invalid_percentile_is_not_silently_zero(values, p):
    with pytest.raises(ValueError):
        percentile(values, p)


def test_reference_score_requires_actual_available_citations():
    case = load_suite().questions[0]
    assert case.answer is not None
    assert exact_answer_correct(
        case, "  " + case.answer.upper() + "\n", case.evidence, case.evidence
    )
    assert not exact_answer_correct(case, case.answer, [], case.evidence)
    assert not exact_answer_correct(case, case.answer, case.evidence, [])
    assert not exact_answer_correct(
        case, case.answer, case.evidence, case.evidence, error="timeout"
    )
    assert not exact_answer_correct(case, None, [], case.evidence)
    assert not exact_answer_correct(
        case, case.answer.replace("1400", "1401"), case.evidence, case.evidence
    )


def test_abstention_requires_explicit_valid_output():
    case = load_suite().questions[-1]
    assert exact_answer_correct(case, None, [], [])
    assert not exact_answer_correct(case, None, [], [], error="invalid_json")
    assert not exact_answer_correct(case, "I don't know", [], [])
    assert not exact_answer_correct(case, None, ["fabricated"], [])
