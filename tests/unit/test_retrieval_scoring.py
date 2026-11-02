"""The composite score: each term, the decay calibration, and MMR selection.

These assert *mechanisms* rather than aggregate scores. 6.3's measurement found
that composite scoring does not improve the probe averages over hybrid fusion
alone, so an aggregate assertion here would either be vacuous or would lock in a
number the measurement does not support. What is testable is that each term moves
the memory it is supposed to move, which is what makes the ablation in 6.7
interpretable and what the decision inspector will show a human.
"""

from __future__ import annotations

import math
import uuid

import pytest
from app.domain.memory import Memory
from app.memory.scoring import (
    MAX_RUN_ROUNDS,
    NEUTRAL_AFFINITY,
    RECENCY_LAMBDA,
    SELF_AFFINITY,
    Candidate,
    ProvenanceAffinity,
    RetrievalWeights,
    importance,
    jaccard,
    recency,
    redundancy_against,
    select_mmr,
    term_scores,
    weighted,
)
from pydantic import ValidationError

RUN = uuid.uuid4()


def memory(
    *,
    round_number: int = 5,
    importance_score: int = 5,
    text: str = "Beta cut its price.",
    actor: str | None = None,
) -> Memory:
    return Memory(
        id=uuid.uuid4(),
        run_id=RUN,
        agent_id="buyer_1",
        kind="observation",
        text=text,
        importance=importance_score,
        round=round_number,
        provenance={"actor_id": actor} if actor else {},
        valid_from=round_number,
        dedupe_key=f"key-{text[:16]}-{round_number}-{importance_score}",
    )


# ------------------------------------------------------------------- weights


def test_the_prd_defaults_are_what_the_prd_says() -> None:
    weights = RetrievalWeights()

    assert (weights.relevance, weights.recency, weights.importance) == (0.35, 0.20, 0.20)
    assert (weights.social, weights.redundancy) == (0.15, 0.10)


def test_a_negative_weight_is_refused() -> None:
    """These arrive from UI sliders and, in Phase 9, from agent traits. A negative
    weight would invert a term silently."""
    with pytest.raises(ValidationError):
        RetrievalWeights(recency=-0.1)


def test_weights_that_rank_nothing_are_refused() -> None:
    """All-zero would score every memory alike while looking like configuration
    rather than a bug. Redundancy alone cannot rank — it only penalises."""
    with pytest.raises(ValidationError, match="every ranking weight is zero"):
        RetrievalWeights(relevance=0, recency=0, importance=0, social=0, redundancy=0.5)


def test_weights_need_not_sum_to_one() -> None:
    """Deliberate: turning one term off must not silently reweight the others, or
    an ablation row would measure two changes at once."""
    weights = RetrievalWeights(relevance=0.35, recency=0.0, importance=0.0, social=0.0)

    assert weights.relevance == 0.35


# ------------------------------------------------------- the decay calibration


def test_the_recency_term_halves_over_a_whole_run() -> None:
    assert recency(memory(round_number=0), int(MAX_RUN_ROUNDS)) == pytest.approx(0.5, abs=1e-9)
    assert recency(memory(round_number=5), 5) == 1.0


@pytest.mark.parametrize("gap", [1, 5, 10, 14, 19])
def test_importance_beats_recency_for_every_gap_a_run_can_produce(gap: int) -> None:
    """The roadmap's calibration requirement, as the property it actually is.

    A round-1 memory with importance 10 must still outrank a fresh memory with
    importance 5 when they are equally relevant — otherwise the board's price
    ceiling is buried by whatever happened most recently. Asserting the property
    rather than λ means changing the weights re-checks the behaviour instead of
    silently breaking it.

    This caught the constant being wrong: a half-life of 14 rounds made the two
    terms exactly *equal* at a gap of 14, which is a tie rather than the required
    win. The half-life is the run length for that reason.
    """
    weights = RetrievalWeights()
    old_important = Candidate(memory=memory(round_number=1, importance_score=10), relevance=1.0)
    fresh_mediocre = Candidate(
        memory=memory(round_number=1 + gap, importance_score=5), relevance=1.0
    )
    at_round = 1 + gap
    affinity = ProvenanceAffinity()

    scores = {
        label: weighted(
            term_scores(candidate, viewer="buyer_1", as_of_round=at_round, affinity=affinity),
            weights,
        )
        for label, candidate in (("old", old_important), ("fresh", fresh_mediocre))
    }

    assert scores["old"] > scores["fresh"], (
        f"a round-1 importance-10 memory lost to a fresh importance-5 one at a gap of {gap}"
    )


def test_the_prd_lambda_would_have_failed_that_property() -> None:
    """λ = 0.25 is a half-life of 2.8 rounds — right for Generative Agents, whose
    steps are minutes of a day, wrong for a 20-round negotiation."""
    weights = RetrievalWeights()
    old = Candidate(memory=memory(round_number=1, importance_score=10), relevance=1.0)
    fresh = Candidate(memory=memory(round_number=11, importance_score=5), relevance=1.0)
    affinity = ProvenanceAffinity()

    def score(candidate: Candidate, lam: float) -> float:
        return weighted(
            term_scores(candidate, viewer="buyer_1", as_of_round=11, affinity=affinity, lam=lam),
            weights,
        )

    assert score(old, 0.25) < score(fresh, 0.25), "the PRD's decay buries it"
    assert score(old, RECENCY_LAMBDA) > score(fresh, RECENCY_LAMBDA), "the derived decay does not"


def test_a_future_memory_is_not_scored_as_very_recent() -> None:
    """Defensive: retrieval filters the future out before scoring, so a negative
    age means the as-of predicate was bypassed. Scoring it as fresh would reward
    exactly the bug 6.2 fences against."""
    assert recency(memory(round_number=9), 5) == recency(memory(round_number=5), 5)


# -------------------------------------------------------- importance, affinity


def test_importance_is_the_scorer_scale_divided_by_its_maximum() -> None:
    assert importance(memory(importance_score=10)) == 1.0
    assert importance(memory(importance_score=5)) == 0.5


def test_an_agents_own_action_is_trusted_more_than_its_report_of_others() -> None:
    affinity = ProvenanceAffinity()

    assert affinity.affinity("buyer_1", memory(actor="buyer_1")) == SELF_AFFINITY
    assert affinity.affinity("buyer_1", memory(actor="seller_1")) == NEUTRAL_AFFINITY


def test_an_unknown_source_is_neutral_rather_than_untrusted() -> None:
    """A document or a count of firms has no actor. Scoring that zero would
    penalise a memory for being impersonal."""
    assert ProvenanceAffinity().affinity("buyer_1", memory()) == NEUTRAL_AFFINITY


def test_a_trust_table_is_where_phase_nine_plugs_in() -> None:
    affinity = ProvenanceAffinity({"buyer_2": 0.9, "seller_1": 0.2})

    assert affinity.affinity("buyer_1", memory(actor="buyer_2")) == 0.9
    assert affinity.affinity("buyer_1", memory(actor="seller_1")) == 0.2


# ----------------------------------------------------------------- redundancy


def test_redundancy_is_the_maximum_not_the_mean() -> None:
    """One near-duplicate already chosen is the whole objection to adding
    another; averaging would let a memory that duplicates one result and differs
    from six look diverse."""
    candidate = Candidate(memory=memory(text="Beta offered 900 INR a seat."), relevance=1.0)
    selected = [
        Candidate(memory=memory(text="Beta offered 900 INR a seat."), relevance=1.0),
        Candidate(memory=memory(text="The air conditioning was repaired."), relevance=1.0),
        Candidate(memory=memory(text="Lunch was at the depot."), relevance=1.0),
    ]

    assert redundancy_against(candidate, selected) == pytest.approx(1.0)


def test_nothing_selected_means_nothing_is_redundant() -> None:
    assert redundancy_against(Candidate(memory=memory(), relevance=1.0), []) == 0.0


def test_token_overlap_catches_a_paraphrase_the_vectors_might_not() -> None:
    """The two signals fail differently, so the larger is taken. These two
    memories say the same thing in nearly the same words."""
    first = "Beta Payroll offered 900 INR per seat if I sign a two-year term."
    second = "Beta Payroll put a two-year deal on the table at 900 INR a seat."

    unrelated = jaccard(first, "The office air conditioning was repaired.")

    # A relative claim, not a threshold: the absolute Jaccard of two paraphrases
    # is only about 0.3, which at the PRD's redundancy weight of 0.10 is a
    # penalty of 0.03 — enough to break a tie and not enough to drop a duplicate
    # on its own. That is a finding about the weight, not about the measure.
    assert jaccard(first, second) > 8 * unrelated
    assert unrelated < 0.05


def test_redundancy_uses_vectors_when_both_sides_have_them() -> None:
    """A paraphrase with no shared vocabulary is caught by the embedding and not
    by the tokens."""
    left = [1.0, 0.0, 0.0]
    candidate = Candidate(memory=memory(text="alpha beta"), relevance=1.0, vector=left)
    selected = [Candidate(memory=memory(text="gamma delta"), relevance=1.0, vector=left)]

    assert jaccard("alpha beta", "gamma delta") == 0.0
    assert redundancy_against(candidate, selected) == pytest.approx(1.0)


# -------------------------------------------------------------- MMR selection


def components_for(candidates: list[Candidate], **overrides: dict[str, float]) -> dict:
    return {
        str(candidate.memory.id): overrides.get(
            str(candidate.memory.id),
            {
                "relevance": candidate.relevance,
                "recency": 1.0,
                "importance": 0.5,
                "social": 0.5,
            },
        )
        for candidate in candidates
    }


def test_mmr_drops_a_near_duplicate_in_favour_of_something_new() -> None:
    """The behaviour `p12` needs: a broad question should not be answered with
    three phrasings of one fact."""
    duplicate_a = Candidate(
        memory=memory(text="Beta Payroll offered 900 INR per seat for two years."), relevance=1.0
    )
    duplicate_b = Candidate(
        memory=memory(text="Beta Payroll offered 900 INR per seat for two years again."),
        relevance=0.99,
    )
    different = Candidate(
        memory=memory(text="My board set a ceiling of 1,000 INR per seat."), relevance=0.80
    )
    candidates = [duplicate_a, duplicate_b, different]

    weights = RetrievalWeights(relevance=0.35, redundancy=0.60)
    chosen = select_mmr(candidates, components_for(candidates), weights, limit=2)

    picked = [candidate.memory.text for candidate, _, _ in chosen]
    assert picked[0] == duplicate_a.memory.text
    assert "board" in picked[1], "the second pick should add something, not repeat"


def test_without_a_redundancy_weight_mmr_is_plain_ranking() -> None:
    """Which is what makes the `+redundancy` ablation row isolate one change."""
    first = Candidate(memory=memory(text="Beta cut to 900."), relevance=1.0)
    second = Candidate(memory=memory(text="Beta cut to 900 again."), relevance=0.99)
    candidates = [first, second]

    weights = RetrievalWeights(relevance=0.35, redundancy=0.0)
    chosen = select_mmr(candidates, components_for(candidates), weights, limit=2)

    assert [candidate.memory.text for candidate, _, _ in chosen] == [
        first.memory.text,
        second.memory.text,
    ]


def test_selection_reports_every_term_including_the_penalty() -> None:
    """So the inspector can explain a pick, and so an ablation can attribute a
    win to the term that earned it."""
    candidates = [
        Candidate(memory=memory(text="Beta cut to 900."), relevance=1.0),
        Candidate(memory=memory(text="Beta cut to 900 again."), relevance=0.9),
    ]

    chosen = select_mmr(candidates, components_for(candidates), RetrievalWeights(), limit=2)

    _, _, parts = chosen[1]
    assert set(parts) >= {"relevance", "recency", "importance", "social", "redundancy"}
    assert parts["redundancy"] > 0.0, "the second pick overlaps the first"


def test_selection_stops_at_the_limit_and_at_the_candidates() -> None:
    candidates = [
        Candidate(memory=memory(text=f"thing {index}"), relevance=1.0) for index in range(3)
    ]
    components = components_for(candidates)

    assert len(select_mmr(candidates, components, RetrievalWeights(), limit=2)) == 2
    assert len(select_mmr(candidates, components, RetrievalWeights(), limit=9)) == 3
    assert select_mmr([], {}, RetrievalWeights(), limit=5) == []


def test_the_recency_term_is_what_separates_two_otherwise_equal_memories() -> None:
    """One term at a time, which is what the ablation rows mean."""
    old = Candidate(memory=memory(round_number=1), relevance=1.0)
    new = Candidate(memory=memory(round_number=10), relevance=1.0)
    affinity = ProvenanceAffinity()
    weights = RetrievalWeights(relevance=0.35, recency=0.20, importance=0.0, social=0.0)

    scores = [
        weighted(
            term_scores(candidate, viewer="buyer_1", as_of_round=10, affinity=affinity), weights
        )
        for candidate in (old, new)
    ]

    assert scores[1] > scores[0]
    assert math.isclose(scores[1] - scores[0], 0.20 * (1 - recency(old.memory, 10)), abs_tol=1e-9)
