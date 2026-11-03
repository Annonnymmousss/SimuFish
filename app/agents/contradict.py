"""The model-backed classifier behind bi-temporal invalidation.

The scoping in `app/memory/contradiction.py` decides *which* pairs are worth
asking about; this asks. One call per surviving candidate, which after the
subject filter is usually zero or one.

**The asymmetry in the prompt is the important part.** A missed contradiction
leaves an agent holding two versions of a fact — retrieval surfaces both, and a
later round can still sort it out. A *wrong* contradiction retires a memory that
was still true, and nothing downstream notices: the agent simply stops knowing
something, and the only trace is a `contradicts` link nobody reads. So the
degraded answer is `unrelated`, and the prompt says to prefer it under
uncertainty.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from app.core.logging import get_logger
from app.llm.errors import LLMError
from app.memory.contradiction import Classification, Verdict

_log = get_logger("app.agents.contradict")


class Classified(BaseModel):
    classification: Classification
    reason: str = Field(min_length=10, max_length=200)


def _time_is_not_a_contradiction(held: str, incoming: str) -> object:
    """Gate 2: two statements about different moments are a trend, not a conflict.

    The most common false positive, and the one with the worst consequence. "Beta
    charged 1,400 in round 1" and "Beta charges 900 now" are both true, and
    retiring the first destroys the trend an agent needs to see that Beta is
    conceding. Checked here rather than trusted to the prompt because it is
    cheap to check and expensive to get wrong.
    """

    def check(value: Classified) -> list[str]:
        if value.classification != "contradicts":
            return []
        rounds = {"round", "earlier", "previously", "then", "at the time"}
        both_dated = any(word in held.casefold() for word in rounds) and any(
            word in incoming.casefold() for word in rounds
        )
        if both_dated and "same" not in value.reason.casefold():
            return [
                "both statements name a point in time, so they describe different "
                "moments and support each other as a trend rather than conflicting; "
                "answer contradicts only if they are claims about the same moment, "
                "and say so in the reason"
            ]
        return []

    return check


class LLMClassifier:
    """`Classifier` for the write path: one call per scoped candidate."""

    def __init__(
        self,
        caller: StructuredCaller | LLMPipeline,
        *,
        prompts: PromptRegistry | None = None,
        max_repairs: int = 1,
    ) -> None:
        self._caller = caller
        self._prompts = prompts or PromptRegistry()
        #: One repair, not two. The fallback here is safe — `unrelated` changes
        #: nothing — so a second repair spends tokens to avoid an outcome that
        #: costs a row.
        self._max_repairs = max_repairs

    async def classify(self, candidate: str, incoming: str) -> Verdict:
        try:
            result = await run_structured(
                self._caller,
                task="reconcile",
                prompt=self._prompts.render(
                    "memory.contradiction", held=candidate, incoming=incoming
                ),
                output=Classified,
                checks=[_time_is_not_a_contradiction(candidate, incoming)],  # type: ignore[list-item]
                fallback=lambda: Classified(
                    classification="unrelated",
                    reason="Could not classify reliably; left both memories standing.",
                ),
                max_repairs=self._max_repairs,
                temperature=0.0,
                max_output_tokens=500,
                prompts=self._prompts,
            )
        except LLMError as exc:
            _log.warning("contradiction.unavailable", error=f"{type(exc).__name__}: {exc.code}")
            return Verdict(
                classification="unrelated",
                reason="Not classified: the run's LLM budget was exhausted.",
            )
        return Verdict(classification=result.value.classification, reason=result.value.reason)
