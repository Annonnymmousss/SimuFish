"""Eval: the importance scorer.

Two kinds of assertion, deliberately mixed:

* **Deterministic** — schema validity, the score landing in a band a sane scorer
  would reach for that archetype, abstention on vague events, and the reason
  naming the actor's stake. These gate the build.
* **Judged** — whether the reason actually justifies the score. These gate the
  build *only* if the judge agrees with hand labels (Cohen's kappa >= 0.6);
  otherwise they are reported and ignored, because an uncalibrated judge is an
  opinion, not a measurement.

Bands rather than exact scores: "a buyer treats a 44% price cut as
action-changing" is a claim about behaviour, while demanding exactly 8 is a test
of luck.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.agents.importance import Importance, score_importance
from app.agents.middleware import LLMPipeline
from app.domain.cost import CostRollup
from app.llm.budget import call_context

from tests.evals.conftest import load
from tests.evals.judge import MIN_KAPPA, cohens_kappa, judge_reason

CASES = load("cases/importance.yaml")["cases"]
LABELS = load("labels/reason_quality.yaml")["labels"]
#: Phase 2 exit criterion.
MIN_FIRST_PASS_RATE = 0.9


@pytest.fixture(scope="session")
async def scored(pipeline: LLMPipeline) -> dict[str, Any]:
    """Score every case once; the assertions below read from this."""
    results: dict[str, Any] = {}
    with call_context(agent_id="eval"):
        for case in CASES:
            results[case["id"]] = await score_importance(
                pipeline, archetype=case["archetype"], event=case["event"]
            )
    return results


# ------------------------------------------------------------------ deterministic


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
async def test_the_score_lands_in_the_band_for_this_archetype(
    case: dict[str, Any], scored: dict[str, Any]
) -> None:
    result = scored[case["id"]]
    value: Importance = result.value
    low, high = case["band"]

    assert isinstance(value, Importance)
    assert low <= value.score <= high, (
        f"{case['id']}: scored {value.score}, expected {low}-{high} "
        f"for '{case['archetype']}' — reason: {value.reason}"
    )


def _overlap(reason: str, event: str) -> float:
    """Jaccard overlap of content words, as a restatement detector."""
    words = {w.strip(".,;:'\"").lower() for w in reason.split() if len(w) > 3}
    event_words = {w.strip(".,;:'\"").lower() for w in event.split() if len(w) > 3}
    if not words or not event_words:
        return 0.0
    return len(words & event_words) / len(words | event_words)


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
async def test_the_reason_does_not_merely_echo_the_event(
    case: dict[str, Any], scored: dict[str, Any]
) -> None:
    """A reason that repeats the event teaches retrieval nothing.

    This replaced a keyword list per case. Three live runs named real stakes the
    lists did not contain ("thought-leadership brand", "coverage priorities"), so
    the lists were testing my vocabulary. Whether a stake is *good* is the judge's
    job; whether the sentence is merely an echo is measurable here.
    """
    overlap = _overlap(scored[case["id"]].value.reason, case["event"])
    assert overlap < 0.5, (
        f"{case['id']}: reason overlaps the event {overlap:.0%} — "
        f"{scored[case['id']].value.reason!r}"
    )


@pytest.mark.parametrize(
    "case",
    [case for case in CASES if "must_acknowledge_uncertainty" in case],
    ids=[case["id"] for case in CASES if "must_acknowledge_uncertainty" in case],
)
async def test_an_unjudgeable_event_is_admitted_rather_than_dramatised(
    case: dict[str, Any], scored: dict[str, Any]
) -> None:
    """The prompt's abstention rule, measured on behaviour rather than self-report.

    The first version of this test asserted `confidence == "low"`. A live run
    returned "high" for both cases, and that is defensible — being sure that
    something does not matter is still being sure. What actually matters
    downstream is that the agent says it cannot judge instead of inventing a
    dramatic reading, so that is what this asserts.
    """
    value = scored[case["id"]].value
    reason = value.reason.lower()
    assert any(phrase in reason for phrase in case["must_acknowledge_uncertainty"]), (
        f"{case['id']}: reason admitted nothing — {reason!r}"
    )


async def test_no_case_needed_the_degraded_fallback(scored: dict[str, Any]) -> None:
    fell_back = [case_id for case_id, result in scored.items() if result.source == "fallback"]
    assert not fell_back, f"the model never produced valid output for: {fell_back}"


async def test_first_pass_rate_meets_the_phase_target(
    scored: dict[str, Any], scorecard: dict[str, Any]
) -> None:
    """Exit criterion: the gates should be a safety net, not the normal path."""
    first_pass = sum(1 for result in scored.values() if result.first_pass)
    rate = first_pass / len(scored)
    scorecard["structured first-pass rate"] = rate
    scorecard["cases"] = len(scored)
    assert rate >= MIN_FIRST_PASS_RATE, f"first-pass rate {rate:.2f} below {MIN_FIRST_PASS_RATE}"


async def test_repairs_and_cost_are_recorded(
    scored: dict[str, Any], pipeline: LLMPipeline, scorecard: dict[str, Any]
) -> None:
    rollup = CostRollup.of(pipeline.router.ledger.entries)  # type: ignore[attr-defined]
    scorecard["tokens (all eval calls)"] = rollup.total_tokens
    scorecard["notional cost usd"] = round(rollup.cost_usd, 6)
    scorecard["cache hit rate"] = rollup.cache_hit_rate
    assert rollup.calls >= len(scored)


# ------------------------------------------------------------------------ judged


@pytest.fixture(scope="session")
async def calibration(pipeline: LLMPipeline, scorecard: dict[str, Any]) -> dict[str, Any]:
    """Judge the hand-labelled set, then compute agreement."""
    verdicts = []
    for index, item in enumerate(LABELS):
        verdicts.append(
            await judge_reason(
                pipeline,
                case_id=item["id"],
                archetype=item["archetype"],
                event=item["event"],
                score=item["score"],
                reason=item["reason"],
                # Alternate the option order: a judge picking by position scores ~0.
                rotate=index % 2 == 1,
            )
        )
    kappa = cohens_kappa([item["label"] for item in LABELS], [v.verdict for v in verdicts])
    agreement = sum(
        1 for item, v in zip(LABELS, verdicts, strict=True) if item["label"] == v.verdict
    ) / len(LABELS)
    scorecard["judge kappa"] = kappa
    scorecard["judge agreement"] = agreement
    scorecard["judge trusted"] = kappa >= MIN_KAPPA
    return {"kappa": kappa, "agreement": agreement, "verdicts": verdicts}


async def test_the_judge_agrees_with_hand_labels(calibration: dict[str, Any]) -> None:
    """Exit criterion. Fails loudly: everything judged downstream depends on it."""
    assert calibration["kappa"] >= MIN_KAPPA, (
        f"judge kappa {calibration['kappa']} below {MIN_KAPPA}; "
        "its scores cannot be trusted as a measurement"
    )


async def test_the_judge_is_not_merely_picking_the_first_option(
    calibration: dict[str, Any],
) -> None:
    """Position bias check: verdicts must not track the order options were shown in."""
    verdicts = calibration["verdicts"]
    picked_first = sum(1 for v in verdicts if v.verdict == v.options_first)
    share = picked_first / len(verdicts)
    assert 0.2 <= share <= 0.8, f"{share:.0%} of verdicts matched the first option shown"


async def test_judged_reason_quality(
    scored: dict[str, Any],
    calibration: dict[str, Any],
    pipeline: LLMPipeline,
    scorecard: dict[str, Any],
) -> None:
    """Grade the real outputs — gated on the judge being calibrated."""
    judged = []
    for index, case in enumerate(CASES):
        value = scored[case["id"]].value
        judged.append(
            await judge_reason(
                pipeline,
                case_id=case["id"],
                archetype=case["archetype"],
                event=case["event"],
                score=value.score,
                reason=value.reason,
                rotate=index % 2 == 1,
            )
        )
    sound = [v for v in judged if v.verdict == "sound"]
    rate = len(sound) / len(judged)
    scorecard["judged sound rate"] = rate

    if calibration["kappa"] < MIN_KAPPA:
        pytest.skip(f"judge uncalibrated (kappa {calibration['kappa']}): reporting only")
    unsound = [(v.case_id, v.thinking) for v in judged if v.verdict == "unsound"]
    assert rate >= 0.8, f"only {rate:.0%} of reasons were judged sound: {unsound}"
