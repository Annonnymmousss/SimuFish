"""Memory judging with separate calibration, frozen inputs and fail-closed scores.

No automatically derived or assistant-authored labels count as human review.
The old Phase 2 importance judge is intentionally not reused as calibration for
these different ability rubrics and actual answer-model families.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import yaml
from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, extract_json
from app.llm.base import ChatMessage, ChatRequest
from app.llm.cache import cache_key
from app.llm.registry import ModelRegistry
from pydantic import Field

from tests.evals.memory_cases import CASES, Dimension, FixtureModel, load_suite
from tests.evals.memory_replay import FrozenAnswerInput, ReplayManifest, load_replay_inputs

VERDICTS = ("correct", "incorrect")
Verdict = Literal["correct", "incorrect"]
RUBRICS = CASES.parent / "memory_judge_rubrics.yaml"
ANSWER_RECORDINGS = Path("tests/evals/fixtures/memory_answers")
DIMENSIONS: tuple[Dimension, ...] = (
    "extraction",
    "multi_round",
    "temporal",
    "knowledge_updates",
    "abstention",
)


class Rubrics(FixtureModel):
    version: Literal["memory-judge-v1"]
    rubrics: dict[Dimension, str]


def load_rubrics() -> Rubrics:
    rules = Rubrics.model_validate(yaml.safe_load(RUBRICS.read_text()))
    if set(rules.rubrics) != set(DIMENSIONS) or any(len(r) < 50 for r in rules.rubrics.values()):
        raise ValueError("all five dimensions need substantive rubrics")
    return rules


@dataclass(frozen=True)
class JudgeInput:
    frozen: FrozenAnswerInput
    source_model: str
    raw: str
    source_key: str

    @property
    def id(self) -> str:
        return f"{self.frozen.variant}:{self.frozen.case.id}"

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(
            json.dumps(
                {
                    "id": self.id,
                    "question": self.frozen.case.model_dump(mode="json"),
                    "context": self.frozen.observation.context,
                    "raw": self.raw,
                    "source_key": self.source_key,
                    "source_model": self.source_model,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()


def load_judge_inputs(directory: Path = ANSWER_RECORDINGS) -> tuple[JudgeInput, ...]:
    manifest = ReplayManifest.model_validate(
        yaml.safe_load((directory / "manifest.yaml").read_text())
    )
    suite = load_suite()
    frozen = load_replay_inputs(
        directory, suite, suite.materialize(uuid4()), model=manifest.model, split="test"
    )
    by_pair: dict[tuple[str, str], Any] = {(i.variant, i.question_id): i for i in manifest.items}
    result = []
    for item in frozen:
        key = by_pair[item.variant, item.case.id].key
        record = json.loads((directory / f"{key[:16]}.json").read_text())["response"]
        result.append(JudgeInput(item, record["model"], record["text"], key))
    return tuple(result)


def select_samples(
    inputs: Sequence[JudgeInput],
) -> tuple[tuple[JudgeInput, ...], tuple[JudgeInput, ...]]:
    """Six unique questions/dimension for calibration, two for sampled scoring.

    Question groups (all three variants) are disjoint, not just response IDs.
    Sampling never looks at labels, answers, judge outputs or retrieval scores.
    """
    calibration: list[JudgeInput] = []
    evaluation: list[JudgeInput] = []
    for dim in DIMENSIONS:
        own = [item for item in inputs if item.frozen.case.dimension == dim]
        questions = sorted(
            {i.frozen.case.id for i in own},
            key=lambda q: hashlib.sha256(f"memory-judge-sample-v1:{q}".encode()).hexdigest(),
        )
        if len(questions) < 8:
            raise ValueError("need eight distinct question groups per dimension")
        for n, qid in enumerate(questions[:8]):
            variants = sorted(
                [i for i in own if i.frozen.case.id == qid], key=lambda i: i.frozen.variant
            )
            if len(variants) != 3:
                raise ValueError("each sampled question requires three variants")
            (calibration if n < 6 else evaluation).append(variants[n % 3])
    return tuple(calibration), tuple(evaluation)


class HumanAnnotation(FixtureModel):
    id: str
    input_sha256: str
    label: Verdict | None = None
    rationale: str | None = None


class HumanLabels(FixtureModel):
    version: Literal[1] = 1
    status: Literal["pending", "human_reviewed"] = "pending"
    reviewer: str | None = None
    annotations: tuple[HumanAnnotation, ...]


def validate_human_labels(labels: HumanLabels, samples: Sequence[JudgeInput]) -> None:
    expected = {item.id: item.fingerprint for item in samples}
    if len(labels.annotations) != 30 or len(expected) != 30:
        raise ValueError("calibration requires exactly 30 unique samples")
    if Counter(a.id for a in labels.annotations) != Counter(expected.keys()):
        raise ValueError("human labels must cover exactly the frozen calibration IDs")
    if any(expected[a.id] != a.input_sha256 for a in labels.annotations):
        raise ValueError("human annotations are stale for these answer inputs")
    if labels.status != "human_reviewed" or not labels.reviewer or not labels.reviewer.strip():
        raise ValueError("30 human labels and a named reviewer are required; review is pending")
    if any(
        a.label is None or not a.rationale or not a.rationale.strip() for a in labels.annotations
    ):
        raise ValueError("every human annotation needs a verdict and rationale")
    if len({a.label for a in labels.annotations}) < 2:
        raise ValueError(
            "calibration needs both categories; single-category kappa is not informative"
        )


def cohens_kappa(labels: Sequence[Verdict], predictions: Sequence[Verdict]) -> float | None:
    if len(labels) != len(predictions) or not labels:
        raise ValueError("kappa requires paired nonempty observations")
    n = len(labels)
    agreements = sum(a == b for a, b in zip(labels, predictions, strict=True))
    expected_pairs = sum(labels.count(c) * predictions.count(c) for c in VERDICTS)
    denominator = n * n - expected_pairs
    return (n * agreements - expected_pairs) / denominator if denominator else None


class JudgeVerdict(FixtureModel):
    assessment: str = Field(min_length=10, max_length=600)
    verdict: Verdict


def judge_request(item: JudgeInput, ordinal: int) -> tuple[ChatRequest, dict[str, Any]]:
    rules = load_rubrics()
    candidate = {"role": "candidate", "raw_response": item.raw}
    reference = {"role": "reference", "answer": item.frozen.case.answer}
    cards = [candidate, reference] if ordinal % 2 == 0 else [reference, candidate]
    options = list(VERDICTS if (ordinal // 2) % 2 == 0 else reversed(VERDICTS))
    prompt = PromptRegistry().render(
        "judge.memory_answer",
        dimension=item.frozen.case.dimension,
        rubric=rules.rubrics[item.frozen.case.dimension],
        scope=f"{item.frozen.case.agent}, round {item.frozen.case.round}",
        question=item.frozen.case.question,
        cards=json.dumps(dict(zip(("A", "B"), cards, strict=True))),
        context=item.frozen.observation.context,
        options=", ".join(options),
    )
    request = ChatRequest(
        messages=(ChatMessage("user", prompt.text),),
        prompt_version=prompt.version,
        temperature=0.0,
        seed=7,
        max_output_tokens=2048,
        timeout_s=60,
    )
    return request, {"candidate_position": "A" if ordinal % 2 == 0 else "B", "options": options}


def require_different_family(source_model: str, judge_model: str) -> None:
    registry = ModelRegistry()
    if registry.get(source_model).family == registry.get(judge_model).family:
        raise ValueError("judge must differ from the actual answer model family")


async def judge_one(
    caller: StructuredCaller, item: JudgeInput, ordinal: int, judge_model: str
) -> dict[str, Any]:
    require_different_family(item.source_model, judge_model)
    request, rotation = judge_request(item, ordinal)
    response = await caller.complete("judge", request)
    if response.model != judge_model:
        raise ValueError("judge model changed; calibration does not transfer across models")
    require_different_family(item.source_model, response.model)
    if response.truncated:
        raise ValueError("truncated judge verdict cannot calibrate or score")
    verdict = JudgeVerdict.model_validate_json(extract_json(response.text))
    return {
        "id": item.id,
        "input_sha256": item.fingerprint,
        "judge_model": response.model,
        "prompt_version": request.prompt_version,
        "request_key": cache_key(ModelRegistry().get(judge_model), request),
        **rotation,
        **verdict.model_dump(),
        "cache_hit": bool(response.metadata.get("cache_hit")),
        "usage": {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "estimated": response.usage.estimated,
        },
    }


class InsufficientAgreement(ValueError):
    def __init__(self, value: float | None) -> None:
        self.kappa = value
        super().__init__(f"judge scores refused: kappa={value!r}, require >= 0.6")


def calibration_gate(
    labels: HumanLabels,
    samples: Sequence[JudgeInput],
    results: Sequence[dict[str, Any]],
    judge_model: str,
) -> float:
    validate_human_labels(labels, samples)
    if len(results) != 30 or Counter(r["id"] for r in results) != Counter(i.id for i in samples):
        raise ValueError("judge results must cover all 30 calibration samples")
    by_id = {item.id: (n, item) for n, item in enumerate(samples)}
    for result in results:
        n, item = by_id[result["id"]]
        request, rotation = judge_request(item, n)
        if (
            result["input_sha256"] != item.fingerprint
            or result["judge_model"] != judge_model
            or result["request_key"] != cache_key(ModelRegistry().get(judge_model), request)
            or any(result[k] != v for k, v in rotation.items())
        ):
            raise ValueError("stale judge calibration binding")
        require_different_family(item.source_model, judge_model)
        JudgeVerdict.model_validate({k: result[k] for k in ("assessment", "verdict")})
    predictions = {r["id"]: r["verdict"] for r in results}
    value = cohens_kappa(
        [a.label for a in labels.annotations if a.label is not None],
        [predictions[a.id] for a in labels.annotations],
    )
    if value is None or value < 0.6:
        raise InsufficientAgreement(value)
    return value


def write_review(samples: Sequence[JudgeInput], labels_path: Path, review_path: Path) -> None:
    """Write an unlabelled human review artifact, never fabricate hand labels."""
    labels = HumanLabels(
        annotations=tuple(HumanAnnotation(id=i.id, input_sha256=i.fingerprint) for i in samples)
    )
    if labels_path.exists():
        raise FileExistsError("refusing to overwrite existing human annotations")
    labels_path.parent.mkdir(parents=True, exist_ok=True)
    labels_path.write_text(yaml.safe_dump(labels.model_dump(mode="json"), sort_keys=False))
    text = [
        "# Memory judge calibration — human review required",
        "",
        "Label all 30 cases correct/incorrect with a short rationale in the companion YAML. "
        "Use the rubric, not exact wording. Then set status to human_reviewed and name the "
        "reviewer. Do not inspect judge predictions before labelling. "
        "These blanks are not human labels.",
        "",
    ]
    for n, item in enumerate(samples, 1):
        case = item.frozen.case
        text += [
            f"## {n}. {item.id}",
            "",
            f"Dimension: {case.dimension}; actor: {case.agent}; round: {case.round}.",
            "",
            "Rubric: " + load_rubrics().rubrics[case.dimension],
            "",
            "Question: " + case.question,
            "",
            "Reference: " + json.dumps(case.answer),
            "",
            "Candidate:",
            "",
            "```text",
            item.raw,
            "```",
            "",
            "Supplied context:",
            "",
            "```text",
            item.frozen.observation.context,
            "```",
            "",
        ]
    review_path.write_text("\n".join(text))
