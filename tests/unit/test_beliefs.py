"""Belief revision: the arithmetic, and the hysteresis that stops it flapping.

The flapping failure is the one worth guarding hardest. Evidence arrives every
round and points both ways; without a dead band a belief near the middle crosses
it repeatedly, a `belief_changed` event fires every round, and the timeline whose
purpose is to show *when* an agent changed its mind becomes a strip of noise.

These tests watch sequences rather than single steps, because the first
implementation of the band passed every single-step test and froze beliefs solid
— one at 0.55 met with contradicting evidence was pushed back to 0.55 forever.
"""

from __future__ import annotations

import uuid

import pytest
from app.domain.memory import Belief, Memory
from app.memory.beliefs import (
    ALPHA_CREDULOUS,
    ALPHA_SKEPTICAL,
    HYSTERESIS_BAND,
    MAX_CONFIDENCE,
    MIN_CONFIDENCE,
    MIN_STEP,
    NEUTRAL,
    alpha_for,
    apply_evidence,
    calibration,
    evidence_strength,
    held,
    revise,
)

RUN = uuid.uuid4()


def belief(confidence: float = 0.5, *, evidence: tuple[uuid.UUID, ...] = ()) -> Belief:
    return Belief(
        id=uuid.uuid4(),
        run_id=RUN,
        agent_id="buyer_1",
        subject="Beta Payroll",
        predicate="will_hold",
        object="its price above 1,000 INR",
        confidence=confidence,
        evidence_memory_ids=evidence,
        updated_round=3,
    )


def memory(*, importance: int = 6, round_number: int = 5) -> Memory:
    return Memory(
        id=uuid.uuid4(),
        run_id=RUN,
        agent_id="buyer_1",
        kind="observation",
        text="Beta Payroll offered 900 INR per seat.",
        importance=importance,
        round=round_number,
        valid_from=round_number,
        dedupe_key=f"key-{uuid.uuid4().hex[:10]}",
    )


def trace(start: float, directions: list[str], **kwargs: float) -> list[float]:
    confidence = start
    out = [confidence]
    for direction in directions:
        confidence = revise(
            confidence,
            direction=direction,  # type: ignore[arg-type]
            trust=kwargs.get("trust", 1.0),
            strength=kwargs.get("strength", 0.6),
            skepticism=kwargs.get("skepticism", 0.5),
        )
        out.append(confidence)
    return out


# ---------------------------------------------------------------- the alpha


def test_a_skeptical_agent_moves_less_on_the_same_evidence() -> None:
    assert alpha_for(0.0) == pytest.approx(ALPHA_CREDULOUS)
    assert alpha_for(1.0) == pytest.approx(ALPHA_SKEPTICAL)
    assert ALPHA_SKEPTICAL < alpha_for(0.5) < ALPHA_CREDULOUS


def test_skepticism_outside_the_unit_range_is_clamped() -> None:
    """Traits arrive from Phase 9's generator, and a trait out of range should
    saturate rather than invert the rule."""
    assert alpha_for(-1.0) == pytest.approx(ALPHA_CREDULOUS)
    assert alpha_for(2.0) == pytest.approx(ALPHA_SKEPTICAL)


def test_evidence_strength_is_the_importance_the_write_path_already_scored() -> None:
    assert evidence_strength(memory(importance=10)) == 1.0
    assert evidence_strength(memory(importance=5)) == 0.5


# ----------------------------------------------------------- single steps


def test_supporting_evidence_raises_confidence() -> None:
    assert revise(0.60, direction="supports", trust=1.0, strength=0.6) > 0.60


def test_contradicting_evidence_lowers_it() -> None:
    assert revise(0.80, direction="contradicts", trust=1.0, strength=0.6) < 0.80


def test_an_untrusted_source_moves_nothing() -> None:
    assert revise(0.60, direction="supports", trust=0.0, strength=1.0) == 0.60


def test_trivial_evidence_moves_nothing() -> None:
    """Below `MIN_STEP` the revision is not worth a row's churn or a timeline
    marker, so the confidence comes back untouched."""
    assert revise(0.60, direction="supports", trust=0.05, strength=0.1) == 0.60


def test_confidence_never_reaches_certainty() -> None:
    """An agent at 1.0 can never be moved by anything, which is
    indistinguishable from a bug."""
    confidence = 0.5
    for _ in range(40):
        confidence = revise(confidence, direction="supports", trust=1.0, strength=1.0)
    assert confidence == MAX_CONFIDENCE

    for _ in range(80):
        confidence = revise(confidence, direction="contradicts", trust=1.0, strength=1.0)
    assert confidence == MIN_CONFIDENCE


# --------------------------------------------------------------- hysteresis


def test_a_belief_under_pressure_is_not_frozen() -> None:
    """The bug the first implementation had: applying the band to every result
    rather than only to crossings pushed a belief at 0.55 back to 0.55 every
    time, so no amount of evidence could move it. Hysteresis must slow a
    reversal, not forbid it — and only a sequence shows the difference."""
    path = trace(0.55, ["contradicts"] * 4)

    assert path[-1] < MIN_CONFIDENCE + 0.2
    assert len(set(path)) == len(path), "every step moved"


def test_flipping_a_stance_costs_two_pieces_of_evidence() -> None:
    path = trace(0.55, ["contradicts", "contradicts"])

    assert held(path[0]) and held(path[1]), "the first only brings it to the line"
    assert not held(path[2]), "the second carries it across"


def test_alternating_evidence_never_flips_the_stance() -> None:
    """The flapping property, which is the whole reason for the band. Without it
    this sequence would cross the middle three times and emit three timeline
    markers for an agent that learned nothing."""
    path = trace(0.55, ["contradicts", "supports"] * 3)

    assert all(held(value) for value in path), f"stance flapped: {path}"


def test_a_belief_at_rest_sits_just_on_its_own_side() -> None:
    """The two resting points. A belief under pressure that cannot cross stops
    here rather than somewhere its stance is ambiguous."""
    from_above = trace(0.55, ["contradicts"])[-1]
    from_below = trace(0.46, ["supports"])[-1]

    assert from_above == NEUTRAL and held(from_above)
    assert from_below == pytest.approx(NEUTRAL - MIN_STEP) and not held(from_below)


def test_strong_evidence_can_cross_in_one_step() -> None:
    """Hysteresis slows a reversal; it does not require a fixed number of
    steps. A maximally important memory from a trusted source on a credulous
    agent clears the band at once."""
    path = trace(0.60, ["contradicts"], trust=1.0, strength=1.0, skepticism=0.0)

    assert not held(path[-1])
    assert abs(path[-1] - NEUTRAL) >= HYSTERESIS_BAND


# -------------------------------------------------------- applying evidence


def test_applying_evidence_records_it_on_the_belief() -> None:
    """Which is what the calibration check reads: a confident belief ought to be
    a well-evidenced one, and that is only checkable if the evidence is recorded
    rather than inferred from the confidence."""
    source = memory(importance=8)

    updated, change = apply_evidence(belief(0.70), source, direction="contradicts", trust=1.0)

    assert change is not None
    assert updated.evidence_memory_ids == (source.id,)
    assert updated.confidence < 0.70
    assert updated.updated_round == source.round


def test_the_same_evidence_twice_is_counted_once() -> None:
    """A replayed round offers the same evidence again, and counting it twice
    would make the belief look better supported than it is — which is exactly
    what the calibration check would then fail to spot."""
    source = memory()
    first, _ = apply_evidence(belief(0.70), source, direction="supports", trust=1.0)
    second, _ = apply_evidence(first, source, direction="supports", trust=1.0)

    assert second.evidence_memory_ids == (source.id,)
    assert second is first, "replaying evidence must not move confidence twice"


def test_a_weightless_claim_is_not_recorded_as_evidence() -> None:
    """A source with no credibility has not given the agent evidence, and
    recording it would inflate the count the calibration check reads — in the
    opposite direction from the saturation case below."""
    original = belief(0.70)

    updated, change = apply_evidence(original, memory(), direction="supports", trust=0.0)

    assert change is None
    assert updated is original


def test_evidence_that_counted_is_recorded_even_at_the_ceiling() -> None:
    """The other half: the confidence had no room, but the evidence did bear on
    the claim and the record has to show it."""
    original = belief(MAX_CONFIDENCE)

    updated, change = apply_evidence(
        original, memory(importance=8), direction="supports", trust=1.0
    )

    assert change is None, "nothing moved, so nothing goes on the timeline"
    assert updated is not original
    assert len(updated.evidence_memory_ids) == 1
    assert updated.confidence == pytest.approx(MAX_CONFIDENCE)


def test_a_change_reports_whether_the_stance_flipped() -> None:
    """The timeline marks these differently: a conviction strengthening is a
    footnote, changing its mind is the story."""
    _, strengthened = apply_evidence(belief(0.70), memory(), direction="supports", trust=1.0)
    _, first_push = apply_evidence(belief(0.55), memory(), direction="contradicts", trust=1.0)
    _, flipped = apply_evidence(belief(NEUTRAL), memory(), direction="contradicts", trust=1.0)

    assert strengthened is not None and not strengthened.stance_flipped
    assert first_push is not None and not first_push.stance_flipped
    assert flipped is not None and flipped.stance_flipped
    assert flipped.event_type == "belief_changed"
    assert flipped.delta < 0


def test_the_reason_is_carried_so_a_human_can_read_why() -> None:
    _, change = apply_evidence(
        belief(0.70),
        memory(),
        direction="contradicts",
        trust=1.0,
        reason="the offered price fell below the threshold",
    )

    assert change is not None
    assert "below the threshold" in change.reason


# -------------------------------------------------------------- calibration


def test_calibration_is_high_when_confidence_tracks_evidence() -> None:
    """7.4's question: are the beliefs an agent is most sure of the ones with the
    most behind them?"""
    beliefs = [
        belief(0.3, evidence=tuple(uuid.uuid4() for _ in range(1))),
        belief(0.5, evidence=tuple(uuid.uuid4() for _ in range(3))),
        belief(0.7, evidence=tuple(uuid.uuid4() for _ in range(5))),
        belief(0.9, evidence=tuple(uuid.uuid4() for _ in range(9))),
    ]

    coefficient, count = calibration(beliefs)

    assert count == 4
    assert coefficient == pytest.approx(1.0)


def test_calibration_is_negative_when_confidence_runs_ahead_of_evidence() -> None:
    """The failure worth detecting: an agent most sure of the things it has least
    reason for."""
    beliefs = [
        belief(0.9, evidence=()),
        belief(0.7, evidence=tuple(uuid.uuid4() for _ in range(2))),
        belief(0.3, evidence=tuple(uuid.uuid4() for _ in range(6))),
    ]

    coefficient, _ = calibration(beliefs)

    assert coefficient < 0


def test_calibration_over_too_few_beliefs_says_so() -> None:
    """A correlation over one belief is not evidence of anything, and the caller
    should be able to report that rather than a number."""
    assert calibration([]) == (0.0, 0)
    assert calibration([belief(0.9)]) == (0.0, 1)


def test_tied_confidences_do_not_invent_a_correlation() -> None:
    """A corpus where every belief sits at the same confidence has no ordering to
    correlate, and averaging tied ranks is what keeps that from reading as a
    perfect fit."""
    beliefs = [belief(0.6, evidence=tuple(uuid.uuid4() for _ in range(n))) for n in (1, 4, 7)]

    coefficient, count = calibration(beliefs)

    assert count == 3
    assert coefficient == 0.0
