"""The importance scorer: the first real agent, and the one the evals grade.

Phase 5's memory write path needs exactly this — an observation is only worth
storing, and later worth retrieving, in proportion to what it meant to the actor
who saw it. Scoring is per archetype rather than per agent because a price cut
means the same thing to all three SMB buyers, and doing it once per archetype
instead of once per agent is what keeps the write path affordable on free tiers.

It is deliberately the smallest useful agent: one structured call, a tight output
model, two semantic checks, and a fallback that keeps a simulation running when
the model will not cooperate.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, StructuredResult, run_structured
from app.core.logging import get_logger
from app.llm.errors import BudgetExhaustedError, CacheMissError, LLMError
from app.memory.write import Scored

_log = get_logger("app.agents.importance")

#: What a failed scoring falls back to: remembered, but not acted upon.
NEUTRAL_SCORE = 5
#: Reasons that merely restate the event teach retrieval nothing.
_MIN_REASON_CHARS = 15

Confidence = Literal["low", "medium", "high"]


class Importance(BaseModel):
    """Tight on purpose: every constraint here is one the repair loop can quote."""

    score: int = Field(ge=1, le=10, description="1 = forgettable, 10 = existential")
    confidence: Confidence
    reason: str = Field(min_length=_MIN_REASON_CHARS, max_length=200)


def _reason_is_not_a_restatement(event: str) -> object:
    """Gate 2: a reason that echoes the event adds nothing to a memory."""
    normalised = " ".join(event.lower().split())

    def check(value: Importance) -> list[str]:
        reason = " ".join(value.reason.lower().split())
        if reason.rstrip(".") == normalised.rstrip("."):
            return ["reason restates the event; say what it means for this actor instead"]
        return []

    return check


def _confidence_matches_certainty() -> object:
    """Gate 2: the abstention rule in the prompt, enforced rather than hoped for."""

    def check(value: Importance) -> list[str]:
        if value.confidence == "low" and value.score >= 7:
            return [
                f"score {value.score} with low confidence is contradictory: "
                "either justify the score or lower it"
            ]
        return []

    return check


def neutral(event: str) -> Importance:
    """The degraded answer: keep the memory, admit we do not know its weight."""
    return Importance(
        score=NEUTRAL_SCORE,
        confidence="low",
        reason=f"Could not score reliably; stored at neutral weight: {event[:120]}",
    )


async def score_importance(
    caller: StructuredCaller | LLMPipeline,
    *,
    archetype: str,
    event: str,
    prompts: PromptRegistry | None = None,
    max_repairs: int = 2,
) -> StructuredResult[Importance]:
    """Score one event for one archetype. Never raises: worst case is `neutral`."""
    registry = prompts or PromptRegistry()
    prompt = registry.render("memory.importance", archetype=archetype, event=event)
    return await run_structured(
        caller,
        task="importance",
        prompt=prompt,
        output=Importance,
        checks=[_reason_is_not_a_restatement(event), _confidence_matches_certainty()],  # type: ignore[list-item]
        fallback=lambda: neutral(event),
        max_repairs=max_repairs,
        temperature=0.0,
        # Enough for a reasoning model to think and still answer (Phase 1 lesson).
        max_output_tokens=600,
        prompts=registry,
    )


# ------------------------------------------------- a whole round, in one call


class ScoredObservation(BaseModel):
    """One entry of a batch. No `confidence` field, unlike the single-event form.

    Phase 2's eval found self-reported confidence to be a weak signal, and asking
    for it once per observation multiplies the output tokens of a batch that
    already has to fit in a free tier's budget.
    """

    score: int = Field(ge=1, le=10, description="1 = forgettable, 10 = existential")
    reason: str = Field(min_length=_MIN_REASON_CHARS, max_length=200)


class RoundImportance(BaseModel):
    """Scores for a round's observations, in the order they were given."""

    scores: list[ScoredObservation]


def _one_entry_per_observation(count: int) -> object:
    """Gate 2, and the only one that matters here.

    A batch answer is useless unless it lines up with what was asked: if the
    model merges two similar observations or drops one it thought dull, every
    score after that point is attached to the wrong memory. That is far worse
    than a bad score — it is a *confidently mislabelled* memory — and it is
    invisible without this check. Quoted back to the model, it is also a repair
    the model can act on.
    """

    def check(value: RoundImportance) -> list[str]:
        if len(value.scores) != count:
            return [
                f"returned {len(value.scores)} scores for {count} observations; "
                "there must be exactly one entry per observation, in the same order, "
                "including low scores for observations that do not matter"
            ]
        return []

    return check


def heuristic(observation: str) -> Scored:
    """What to store when no model will answer: a weak, honest guess.

    Deliberately crude, and deliberately not neutral-for-everything. A run whose
    scoring model is unavailable should keep going with memories that are still
    *ordered* — retrieval ranks on importance, and giving every memory a 5
    removes that signal entirely. The three features used here are the ones
    available without understanding the sentence: whether the actor did it
    itself, whether it was private, and whether it carries a number.

    It is not a substitute for scoring and the reason says so, so a human reading
    the inspector can see which memories were weighted by a model and which were
    weighted by arithmetic.
    """
    score = 4
    if observation.startswith("I did this:"):
        score += 2
    if observation.startswith("Privately:"):
        score += 1
    if any(character.isdigit() for character in observation):
        score += 1
    return Scored(
        score=max(MIN_HEURISTIC, min(MAX_HEURISTIC, score)),
        reason="Scored by heuristic: model scoring was unavailable or invalid.",
    )


MIN_HEURISTIC = 1
MAX_HEURISTIC = 8


class BatchImportanceScorer:
    """`ImportanceScorer` for the write path: one call per `(round, archetype)`.

    Falls back to `heuristic` for ordinary provider failures, such as a daily
    quota or no configured provider. Budget and recording errors propagate to
    the executor, which can preserve a pending delivery and stop. That is a
    different failure from a model that answered badly, which `run_structured`
    already repairs and then degrades on its own.
    """

    def __init__(
        self,
        caller: StructuredCaller | LLMPipeline,
        *,
        prompts: PromptRegistry | None = None,
        max_repairs: int = 2,
    ) -> None:
        self._caller = caller
        self._prompts = prompts or PromptRegistry()
        self._max_repairs = max_repairs

    async def score(self, archetype: str, observations: Sequence[str]) -> list[Scored]:
        if not observations:
            return []
        prompt = self._prompts.render(
            "memory.importance_batch",
            archetype=archetype,
            count=len(observations),
            observations="\n".join(
                f"{index + 1}. {text}" for index, text in enumerate(observations)
            ),
        )
        try:
            result = await run_structured(
                self._caller,
                task="importance",
                prompt=prompt,
                output=RoundImportance,
                checks=[_one_entry_per_observation(len(observations))],  # type: ignore[list-item]
                # The fallback has to be the right *length*, or the caller's
                # zip against the observations raises instead of degrading.
                fallback=lambda: RoundImportance(
                    scores=[
                        ScoredObservation(score=h.score, reason=h.reason)
                        for h in (heuristic(text) for text in observations)
                    ]
                ),
                max_repairs=self._max_repairs,
                temperature=0.0,
                # Per observation, plus room for a reasoning model to think.
                max_output_tokens=400 + 80 * len(observations),
                prompts=self._prompts,
            )
        except (BudgetExhaustedError, CacheMissError):
            raise
        except LLMError as exc:
            _log.warning(
                "importance.unavailable",
                archetype=archetype,
                observations=len(observations),
                error=f"{type(exc).__name__}: {exc.code}",
            )
            return [heuristic(text) for text in observations]
        return [Scored(score=entry.score, reason=entry.reason) for entry in result.value.scores]
