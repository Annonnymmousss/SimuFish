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

from typing import Literal

from pydantic import BaseModel, Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, StructuredResult, run_structured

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
