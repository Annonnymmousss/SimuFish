"""LLM-as-judge for eval runs, plus the calibration that lets us trust it.

Three guards, each answering a known failure of LLM judging:

* **An explicit rubric and chain-of-thought.** The judge states its reasoning
  before its verdict, which is what stops it grading tone instead of substance.
* **Rotated option order.** Judges have a documented position bias, so the two
  verdict labels are presented in an order that alternates by item. A judge that
  is really just picking the first option scores ~50% and the calibration fails.
* **A different model family than the generator.** Enforced in the registry
  (`warm()` rejects a judge sharing the persona family), not just intended here.

And one gate: Cohen's kappa against hand labels. Below 0.6 the judge's scores are
reported but **not** used to pass or fail anything.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from pydantic import BaseModel, Field

SOUND = "sound"
UNSOUND = "unsound"
Verdict = Literal["sound", "unsound"]
#: Below this, judge scores are informational only (Cohen's kappa).
MIN_KAPPA = 0.6


class JudgeVerdict(BaseModel):
    thinking: str = Field(min_length=10, max_length=400)
    verdict: Verdict


@dataclass(frozen=True, slots=True)
class Judgement:
    case_id: str
    verdict: Verdict
    thinking: str
    #: Which order the options were shown in, so position bias is auditable.
    options_first: str


async def judge_reason(
    caller: StructuredCaller,
    *,
    case_id: str,
    archetype: str,
    event: str,
    score: int,
    reason: str,
    rotate: bool,
    prompts: PromptRegistry | None = None,
) -> Judgement:
    """Grade one reason. `rotate` flips the option order to expose position bias."""
    registry = prompts or PromptRegistry()
    options = [UNSOUND, SOUND] if rotate else [SOUND, UNSOUND]
    prompt = registry.render(
        "judge.reason_quality",
        archetype=archetype,
        event=event,
        score=score,
        reason=reason,
        options=", ".join(options),
    )
    result = await run_structured(
        caller,
        task="judge",
        prompt=prompt,
        output=JudgeVerdict,
        # A judge that cannot answer is a failed judgement, not a passing grade.
        fallback=lambda: JudgeVerdict(thinking="judge did not answer", verdict=UNSOUND),
        temperature=0.0,
        max_output_tokens=600,
        prompts=registry,
    )
    return Judgement(
        case_id=case_id,
        verdict=result.value.verdict,
        thinking=result.value.thinking,
        options_first=options[0],
    )


def cohens_kappa(labels: Sequence[str], predictions: Sequence[str]) -> float:
    """Agreement beyond chance. 0 means "no better than guessing the base rate"."""
    if len(labels) != len(predictions) or not labels:
        raise ValueError("labels and predictions must be the same non-empty length")

    total = len(labels)
    observed = sum(1 for a, b in zip(labels, predictions, strict=True) if a == b) / total
    categories = set(labels) | set(predictions)
    expected = sum(
        (labels.count(category) / total) * (predictions.count(category) / total)
        for category in categories
    )
    if expected == 1.0:  # every item in one category: kappa is undefined
        return 1.0 if observed == 1.0 else 0.0
    return round((observed - expected) / (1 - expected), 4)
