"""The model-backed half of consolidation: writing the summary.

Merging needs no model — two vectors 0.05 apart are the same sentence, and the
database can say so faster than anything else. Compaction does need one, because
compressing eight rounds into a paragraph while keeping every number is a
judgement, and the judgement that matters is *what not to drop*.

So the output is checked against itself: the model lists the facts it preserved,
and a gate verifies each one actually appears in the summary. That turns "keep
the numbers" from an instruction into something falsifiable — a model that
promises to keep `1,100 INR` and then writes "prices fell" fails the check and is
asked again. Without it, compaction is the one step in the memory layer that can
quietly destroy information, because the originals are kept but nothing retrieves
them once a summary stands in their place.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from app.core.logging import get_logger

_log = get_logger("app.agents.consolidate")

#: Matches the schema's ceiling on a memory, less a margin for the prompt's own
#: framing. A summary is carried in later contexts, so it competes with retrieval
#: for the same budget.
MAX_SUMMARY_CHARS = 900


class Summary(BaseModel):
    """A compressed span, and the specifics it claims to have kept."""

    summary: str = Field(min_length=20, max_length=MAX_SUMMARY_CHARS)
    kept: list[str] = Field(default_factory=list)


def _kept_facts_are_really_there() -> object:
    """Gate 2: the model's own list, checked against its own text.

    A promise to keep `1,100 INR` followed by "prices fell" is the failure this
    step is most prone to and the one nothing downstream could detect — the
    originals are still on disk, but once a summary stands in for them nothing
    retrieves them.
    """

    def check(value: Summary) -> list[str]:
        missing = [
            fact
            for fact in value.kept
            if fact.strip() and fact.strip().casefold() not in value.summary.casefold()
        ]
        if missing:
            return [
                f"the summary does not contain {', '.join(repr(item) for item in missing[:5])}, "
                "which you listed as kept; either include them or do not claim them"
            ]
        return []

    return check


async def compact_span(
    caller: StructuredCaller | LLMPipeline,
    *,
    archetype: str,
    first_round: int,
    last_round: int,
    lines: Sequence[str],
    prompts: PromptRegistry | None = None,
    raise_on_error: bool = False,
) -> Summary | None:
    """Compress a span, or return `None` if it cannot be done faithfully.

    No fallback, deliberately. A degraded summary is an unfaithful record that
    later rounds treat as the record, and the honest alternative is to leave the
    originals uncompacted — which costs rows and loses nothing.
    Perception sets `raise_on_error` so budget/replay failures can reach the run
    controller instead of becoming an unavailable summary.
    """
    registry = prompts or PromptRegistry()
    try:
        result = await run_structured(
            caller,
            task="reflection",
            prompt=registry.render(
                "memory.compact",
                archetype=archetype,
                first_round=first_round,
                last_round=last_round,
                memories="\n".join(lines),
            ),
            output=Summary,
            checks=[_kept_facts_are_really_there()],  # type: ignore[list-item]
            temperature=0.0,
            max_output_tokens=900,
            prompts=registry,
        )
    except Exception as exc:
        if raise_on_error:
            raise
        _log.warning(
            "consolidation.summary_failed",
            rounds=f"{first_round}-{last_round}",
            memories=len(lines),
            error=f"{type(exc).__name__}: {exc}",
        )
        return None
    return result.value
