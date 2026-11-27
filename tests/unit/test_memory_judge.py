"""Hand-worked calibration and deliberately broken judges, never human labels."""

import json
from collections import Counter

import pytest
from app.llm.base import ChatResponse, Usage
from app.llm.cache import cache_key
from app.llm.registry import ModelRegistry

from tests.evals.memory_judge import (
    DIMENSIONS,
    HumanAnnotation,
    HumanLabels,
    InsufficientAgreement,
    calibration_gate,
    cohens_kappa,
    judge_one,
    judge_request,
    load_judge_inputs,
    select_samples,
    validate_human_labels,
)


@pytest.fixture(scope="module")
def samples():
    return select_samples(load_judge_inputs())


def model():
    return ModelRegistry().resolve("judge", override="groq").name


def synthetic_labels(samples):
    return HumanLabels(
        status="human_reviewed",
        reviewer="synthetic unit test, not real human data",
        annotations=tuple(
            HumanAnnotation(
                id=item.id,
                input_sha256=item.fingerprint,
                label="correct" if n < 15 else "incorrect",
                rationale="Synthetic label for gate test.",
            )
            for n, item in enumerate(samples)
        ),
    )


def synthetic_result(item, ordinal, verdict):
    request, rotation = judge_request(item, ordinal)
    return {
        "id": item.id,
        "input_sha256": item.fingerprint,
        "judge_model": model(),
        "prompt_version": request.prompt_version,
        "request_key": cache_key(ModelRegistry().get(model()), request),
        **rotation,
        "assessment": "Synthetic evidence assessment for gate testing.",
        "verdict": verdict,
    }


def test_stratification_group_separation_and_determinism(samples):
    cal, sample = samples
    assert len(cal) == 30 and len(sample) == 10
    assert Counter(i.frozen.case.dimension for i in cal) == dict.fromkeys(DIMENSIONS, 6)
    assert Counter(i.frozen.case.dimension for i in sample) == dict.fromkeys(DIMENSIONS, 2)
    assert len({i.frozen.case.id for i in cal}) == 30
    assert {i.frozen.case.id for i in cal}.isdisjoint(i.frozen.case.id for i in sample)
    again = select_samples(tuple(reversed(load_judge_inputs())))
    assert [[i.id for i in group] for group in again] == [
        [i.id for i in group] for group in samples
    ]


@pytest.mark.parametrize(
    "labels,predictions,expected",
    [
        (["correct", "incorrect"], ["correct", "incorrect"], 1.0),
        (["correct", "incorrect"], ["incorrect", "correct"], -1.0),
        (["correct", "incorrect"], ["correct", "correct"], 0.0),
        (["correct"], ["correct"], None),
    ],
)
def test_kappa_hand_worked(labels, predictions, expected):
    assert cohens_kappa(labels, predictions) == expected


@pytest.mark.parametrize("labels,predictions", [([], []), (["correct"], [])])
def test_undefined_pairing_is_rejected(labels, predictions):
    with pytest.raises(ValueError):
        cohens_kappa(labels, predictions)


def test_review_is_not_inferred_from_filled_or_draft_labels(samples):
    cal, _ = samples
    pending = synthetic_labels(cal).model_copy(update={"status": "pending"})
    with pytest.raises(ValueError, match="review is pending"):
        validate_human_labels(pending, cal)
    with pytest.raises(ValueError, match="named reviewer"):
        validate_human_labels(synthetic_labels(cal).model_copy(update={"reviewer": None}), cal)


@pytest.mark.parametrize(
    "fault", ["fingerprint", "missing", "duplicate", "empty", "single_category"]
)
def test_annotation_integrity(samples, fault):
    cal, _ = samples
    labels = synthetic_labels(cal)
    annotations = list(labels.annotations)
    if fault == "fingerprint":
        annotations[0] = annotations[0].model_copy(update={"input_sha256": "stale"})
    elif fault == "missing":
        annotations.pop()
    elif fault == "duplicate":
        annotations[-1] = annotations[0]
    elif fault == "empty":
        annotations[0] = annotations[0].model_copy(update={"label": None})
    else:
        annotations = [a.model_copy(update={"label": "correct"}) for a in annotations]
    with pytest.raises(ValueError):
        validate_human_labels(labels.model_copy(update={"annotations": tuple(annotations)}), cal)


def test_kappa_gate_accepts_boundary_and_refuses_lower_agreement(samples):
    cal, _ = samples
    labels = synthetic_labels(cal)
    predictions = [a.label for a in labels.annotations]
    for n in range(6):
        predictions[n] = "incorrect"
    results = [synthetic_result(i, n, predictions[n]) for n, i in enumerate(cal)]
    assert calibration_gate(labels, cal, results, model()) == pytest.approx(0.6)
    results[6] = synthetic_result(cal[6], 6, "incorrect")
    with pytest.raises(InsufficientAgreement) as exc:
        calibration_gate(labels, cal, results, model())
    assert exc.value.kappa == pytest.approx(8 / 15)


@pytest.mark.parametrize(
    "field,value",
    [
        ("request_key", "stale"),
        ("input_sha256", "stale"),
        ("candidate_position", "wrong"),
        ("options", ["incorrect", "correct"]),
    ],
)
def test_calibration_does_not_transfer_after_input_or_rotation_changes(samples, field, value):
    cal, _ = samples
    labels = synthetic_labels(cal)
    results = [synthetic_result(i, n, labels.annotations[n].label) for n, i in enumerate(cal)]
    results[0][field] = value
    with pytest.raises(ValueError, match="stale"):
        calibration_gate(labels, cal, results, model())


def test_card_and_verdict_positions_rotate_independently(samples):
    item = samples[0][0]
    combinations = []
    for n in range(4):
        request, metadata = judge_request(item, n)
        assert "assessment:" in request.messages[0].content
        assert "verdict:" in request.messages[0].content
        assert json.dumps(item.raw) in request.messages[0].content
        combinations.append((metadata["candidate_position"], metadata["options"][0]))
    assert len(set(combinations)) == 4


class Caller:
    def __init__(
        self,
        response_model,
        text='{"assessment":"The cited fact supports this answer.","verdict":"correct"}',
        truncated=False,
    ):
        self.model = response_model
        self.text = text
        self.truncated = truncated
        self.calls = 0

    async def complete(self, task, request, *, priority=None):
        self.calls += 1
        return ChatResponse(
            self.text, self.model, "test", Usage(50, 20), 1.0, truncated=self.truncated
        )


async def test_family_guard_checks_actual_generator_before_call(samples):
    item = samples[0][0]
    caller = Caller(item.source_model)
    with pytest.raises(ValueError, match="family"):
        await judge_one(caller, item, 0, item.source_model)
    assert caller.calls == 0


async def test_model_switch_after_call_invalidates_calibration(samples):
    item = samples[0][0]
    with pytest.raises(ValueError, match="model changed"):
        await judge_one(Caller(item.source_model), item, 0, model())


@pytest.mark.parametrize(
    "text,truncated",
    [
        ('{"verdict":"correct"}', False),
        ("bad", False),
        ('{"assessment":"Valid evidence assessment.","verdict":"unsure"}', False),
        ('{"assessment":"Valid evidence assessment.","verdict":"correct"}', True),
    ],
)
async def test_failed_judge_has_no_incorrect_fallback(samples, text, truncated):
    with pytest.raises(ValueError):
        await judge_one(Caller(model(), text, truncated), samples[0][0], 0, model())
