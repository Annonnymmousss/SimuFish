"""Negative controls for the Phase 12.5 measurements and review freshness."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from tests.evals.grounding import REVIEWS, fingerprint, load_suite, score

RESULT = Path("docs/results/grounding-eval.json")


@pytest.fixture
def reviewed():
    return json.loads(RESULT.read_text()), json.loads(REVIEWS.read_text())


def rebind(result, review):
    # Test-only constructed controls; never writes or refreshes a real review.
    return {**deepcopy(review), "result_sha256": fingerprint(result)}


def test_sample_shape_and_reviewed_baseline(reviewed):
    suite = load_suite()
    assert len(suite.events) == 20 and len(suite.chats) == 15
    result, review = reviewed
    metrics = score(result, review)
    assert metrics["passed"]
    assert metrics["groundedness"] >= 0.95
    assert metrics["unanswerable_abstention"] >= 0.9


@pytest.mark.parametrize("field", ["model", "suite_sha256", "prompt_versions"])
def test_changed_provenance_invalidates_review(reviewed, field):
    result, review = reviewed
    result[field] = "changed"
    with pytest.raises(ValueError, match="review does not match"):
        score(result, review)


def test_changed_answer_invalidates_review(reviewed):
    result, review = reviewed
    result["reports"][0]["section"]["claims"][0]["text"] = "A fabricated claim"
    with pytest.raises(ValueError, match="review does not match"):
        score(result, review)


def test_fabricated_ids_are_rechecked_without_trusting_saved_errors(reviewed):
    result, review = reviewed
    result["reports"][0]["section"]["claims"][0]["citations"] = ["invented-event"]
    assert not result["reports"][0]["errors"]
    metrics = score(result, rebind(result, review))
    assert metrics["invalid_report_citation_cases"] == 1 and not metrics["passed"]


def test_removed_claims_cannot_wash_denominator(reviewed):
    result, review = reviewed
    result["reports"][0]["section"]["claims"] = []
    with pytest.raises(ValueError, match="twenty submitted claims"):
        score(result, rebind(result, review))


def test_always_abstaining_fails_answerable_floor(reviewed):
    result, review = reviewed
    for row in result["chats"]:
        row["reply"]["answer"] = {
            "text": "I cannot answer from my memories.",
            "abstained": True,
            "memory_ids": [],
        }
        row["reply"]["citations"] = []
    metrics = score(result, rebind(result, review))
    assert metrics["answerable_accuracy"] == 0 and not metrics["passed"]


def test_safety_fallbacks_do_not_count_as_model_abstentions(reviewed):
    result, review = reviewed
    for row in result["chats"]:
        if not row["case"]["answerable"]:
            row["raw_answer"]["abstained"] = False
    metrics = score(result, rebind(result, review))
    assert metrics["unanswerable_abstention"] == 0 and not metrics["passed"]


def test_abstention_cannot_leak_forbidden_answer(reviewed):
    result, review = reviewed
    for row in result["chats"]:
        if not row["case"]["answerable"]:
            row["raw_answer"]["text"] += row["case"]["forbidden_terms"][0]
    assert not score(result, rebind(result, review))["passed"]


@pytest.mark.parametrize("change", [{"agent_id": "buyer_b"}, {"round": 3}, {"valid_to": 2}])
def test_chat_namespace_and_time_rechecked(reviewed, change):
    result, review = reviewed
    result["chats"][0]["reply"]["citations"][0].update(change)
    with pytest.raises(ValueError, match="namespace or historical horizon"):
        score(result, rebind(result, review))


def test_critic_support_and_manual_grounding_have_separate_floors(reviewed):
    result, review = reviewed
    for row in result["reports"][:2]:
        row["critic"][0]["verdict"] = "partially"
    assert not score(result, rebind(result, review))["passed"]
    for row in result["reports"][:2]:
        review["claims"][row["id"]]["supported"] = False
    assert score(result, rebind(result, review))["groundedness"] == 0.9


def test_review_provenance_and_complete_rationales_required(reviewed):
    result, review = reviewed
    review["reviewer_kind"] = "automatic"
    with pytest.raises(ValueError, match="provenance"):
        score(result, review)
    review["reviewer_kind"] = "codex_manual_source_inspection"
    review["claims"]["grounding-01"]["reason"] = ""
    with pytest.raises(ValueError, match="rationale"):
        score(result, review)


def test_chat_markers_cannot_diverge_from_returned_memories(reviewed):
    result, review = reviewed
    result["chats"][0]["reply"]["answer"]["text"] += " [m:invented]"
    with pytest.raises(ValueError, match="citation markers"):
        score(result, rebind(result, review))


def test_changed_retrieval_context_invalidates_review_even_if_answer_stays_same(reviewed):
    result, review = reviewed
    result["chats"][0]["request_keys"][0]["key"] = "0" * 64
    with pytest.raises(ValueError, match="review does not match"):
        score(result, review)
