"""Distil bounded, cited learnings; a failed distillation contributes nothing."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from pydantic import BaseModel, Field

from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from app.core.logging import get_logger
from app.domain.memory import Memory
from app.domain.semantic import SemanticFact
from app.llm.errors import CacheMissError, LLMError

_log = get_logger("app.agents.distill")


class Learning(BaseModel):
    text: str = Field(min_length=10, max_length=500)
    importance: int = Field(ge=1, le=10)
    cites: list[UUID] = Field(min_length=1, max_length=30)


class Learnings(BaseModel):
    facts: list[Learning] = Field(max_length=5)


async def distill(
    caller: StructuredCaller, memories: Sequence[Memory], *, prompts: PromptRegistry | None = None
) -> tuple[SemanticFact, ...]:
    # Never distil imported knowledge again, or each run launders the previous
    # one's claims into fresh evidence. No citations means no export either.
    sources = {
        memory.id: memory
        for memory in memories
        if memory.kind != "semantic" and memory.source_event_ids
    }
    if not sources:
        return ()

    def grounded(value: Learnings) -> list[str]:
        return [
            f"unknown source memory {identifier}; cite only the supplied ids"
            for fact in value.facts
            for identifier in fact.cites
            if identifier not in sources
        ]

    registry = prompts or PromptRegistry()
    try:
        result = await run_structured(
            caller,
            task="reflection",
            prompt=registry.render(
                "memory.distill",
                memories="\n".join(
                    f"{memory.id} (round {memory.round}): {memory.text}"
                    for memory in sources.values()
                ),
            ),
            output=Learnings,
            checks=[grounded],
            fallback=lambda: Learnings(facts=[]),
            temperature=0.0,
            max_output_tokens=1500,
            prompts=registry,
        )
    except CacheMissError:
        # Missing replay data is a regression, not a reason to learn nothing.
        raise
    except LLMError as exc:
        _log.warning("memory.distillation_unavailable", error=exc.code)
        return ()
    return tuple(
        SemanticFact(
            text=fact.text,
            importance=fact.importance,
            source_memory_ids=tuple(dict.fromkeys(fact.cites)),
            source_event_ids=tuple(
                sorted(
                    {
                        event
                        for identifier in fact.cites
                        for event in sources[identifier].source_event_ids
                    }
                )
            ),
        )
        for fact in result.value.facts
    )
