"""The ranking metrics, against values worked out by hand.

A metric is the piece of an eval nobody checks. If `ndcg_at_10` is quietly wrong
then every row of the Phase 6 ablation table is wrong in the same direction, and
the table still looks plausible — so these tests compute the expected numbers
arithmetically rather than by calling the function they are testing.
"""

from __future__ import annotations

from math import log2

import pytest

from tests.evals.retrieval_metrics import (
    dcg,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    score_probe,
    summarise,
)

RELEVANT = {"a": 2, "b": 1, "c": 1}


def test_a_perfect_ranking_scores_one_everywhere() -> None:
    ranked = ["a", "b", "c", "x", "y"]

    assert precision_at_k(ranked, RELEVANT, 5) == 1.0
    assert recall_at_k(ranked, RELEVANT, 10) == 1.0
    assert ndcg_at_k(ranked, RELEVANT, 10) == 1.0


def test_precision_is_normalised_by_what_was_achievable() -> None:
    """With one relevant memory, a perfect answer must score 1.0 and not 0.2 —
    otherwise the identifier probes look like failures however well they are
    answered."""
    assert precision_at_k(["only", "x", "y"], {"only": 2}, 5) == 1.0
    assert precision_at_k(["x", "only"], {"only": 2}, 5) == 1.0
    assert precision_at_k(["x", "y"], {"only": 2}, 5) == 0.0


def test_precision_counts_only_the_top_k() -> None:
    """A relevant memory at rank 6 does not help P@5."""
    assert precision_at_k(["x", "x", "x", "x", "x", "a"], RELEVANT, 5) == 0.0
    assert recall_at_k(["x", "x", "x", "x", "x", "a"], RELEVANT, 10) == pytest.approx(1 / 3)


def test_two_of_three_found_is_two_thirds_recall() -> None:
    assert recall_at_k(["a", "b", "x"], RELEVANT, 10) == pytest.approx(2 / 3)


def test_dcg_discounts_by_position_as_the_textbook_does() -> None:
    """Computed by hand: gain 3 at rank 1, gain 1 at rank 2."""
    expected = (2**2 - 1) / log2(2) + (2**1 - 1) / log2(3)

    assert dcg([2, 1]) == pytest.approx(expected)
    assert dcg([]) == 0.0


def test_a_grade_two_outranks_two_grade_ones() -> None:
    """The reason the grades exist: one direct answer beats a pile of context."""
    assert dcg([2]) > dcg([1, 1])


def test_ndcg_punishes_a_good_answer_ranked_late() -> None:
    """Both rankings find everything, so recall cannot tell them apart; nDCG can,
    and that is the metric's whole job here."""
    best = ndcg_at_k(["a", "b", "c"], RELEVANT, 10)
    worse = ndcg_at_k(["b", "c", "a"], RELEVANT, 10)

    assert best == 1.0
    assert 0.0 < worse < 1.0
    assert recall_at_k(["a", "b", "c"], RELEVANT) == recall_at_k(["b", "c", "a"], RELEVANT)


def test_ndcg_is_normalised_against_the_best_possible_ordering() -> None:
    """Not against a fixed ideal of k perfect hits: a probe with three labels
    cannot fill ten slots, and scoring it as if it could would cap it below 1."""
    assert ndcg_at_k(["a", "b", "c"], RELEVANT, 10) == 1.0


def test_returning_nothing_when_nothing_is_relevant_is_perfect() -> None:
    """`p14` asks what the agent knew before it knew anything. The right answer
    is silence, and a harness that skipped the probe would lose the only test of
    a retriever's ability to return nothing."""
    assert precision_at_k([], {}, 5) == 1.0
    assert recall_at_k([], {}, 10) == 1.0
    assert ndcg_at_k([], {}, 10) == 1.0


def test_returning_anything_when_nothing_is_relevant_scores_zero() -> None:
    assert precision_at_k(["x"], {}, 5) == 0.0
    assert ndcg_at_k(["x"], {}, 10) == 0.0


def test_a_leak_is_reported_separately_from_the_scores() -> None:
    """A retrieval that saw a future memory has not scored badly, it has answered
    a different question — so it must not be averageable into a quality number."""
    score = score_probe("p13", ["a", "future"], RELEVANT, forbidden=["future"])

    assert score.leaked == ("future",)
    assert not score.clean
    assert score.precision_at_5 > 0.0, "the quality figure is unaffected, by design"


def test_the_summary_weights_every_probe_equally() -> None:
    """Macro, not micro: the broad probe has six labels and the identifier probes
    have one, and micro-averaging would make the hardest cases count least."""
    perfect = score_probe("p1", ["only"], {"only": 2})
    failed = score_probe("p2", ["x"], {"a": 1, "b": 1, "c": 1, "d": 1, "e": 1, "f": 1})

    summary = summarise([perfect, failed])

    assert summary.probes == 2
    assert summary.precision_at_5 == pytest.approx(0.5)
    assert summary.leaks == 0


def test_an_empty_summary_does_not_divide_by_zero() -> None:
    assert summarise([]).probes == 0
