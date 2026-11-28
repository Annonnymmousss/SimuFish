"""After reflection, let the actor choose one bounded, cited core-memory edit."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from app.agents.tools import ToolBelt
from app.domain.memory import MAX_CORE_MEMORY_CHARS, CoreMemory, Memory
from app.domain.tools import ToolResult
from app.llm.errors import CacheMissError, LLMError


class CoreEdit(BaseModel):
    operation: Literal["keep", "append", "replace"]
    content: str = Field(default="", max_length=MAX_CORE_MEMORY_CHARS)
    reason: str = Field(min_length=5, max_length=200)
    cites: list[UUID] = Field(default_factory=list, max_length=3)


async def propose_core_edit(
    caller: StructuredCaller, *, core: CoreMemory, reflections: Sequence[Memory]
) -> CoreEdit | None:
    """Plan a cited edit; applying it remains the responsibility of the scoped tool."""
    if not reflections:
        return None
    known = {memory.id for memory in reflections}

    def grounded(edit: CoreEdit) -> list[str]:
        if edit.operation == "keep":
            return []
        if (
            not edit.content.strip()
            or not edit.cites
            or any(key not in known for key in edit.cites)
        ):
            return ["an edit needs content and citations to the supplied reflection ids"]
        return []

    prompts = PromptRegistry()
    try:
        result = await run_structured(
            caller,
            task="reflection",
            prompt=prompts.render(
                "memory.core_update",
                core=core.block or "(empty)",
                reflections="\n".join(f"{memory.id}: {memory.text}" for memory in reflections),
            ),
            output=CoreEdit,
            checks=[grounded],
            fallback=lambda: CoreEdit(operation="keep", reason="No supported edit could be made."),
            temperature=0.0,
            max_output_tokens=900,
            prompts=prompts,
        )
    except CacheMissError:
        raise
    except LLMError:
        return None
    return result.value


async def update_core(
    caller: StructuredCaller, *, core: CoreMemory, reflections: Sequence[Memory], belt: ToolBelt
) -> ToolResult | None:
    edit = await propose_core_edit(caller, core=core, reflections=reflections)
    if edit is None or edit.operation == "keep":
        return None
    suffix = f" [reflections {','.join(str(identifier) for identifier in edit.cites)}]"
    reason = f"{edit.reason[: 200 - len(suffix)]}{suffix}"
    # The edit still goes through the ordinary tools: privacy, bounds and the
    # transactional audit record cannot be bypassed by this automatic trigger.
    return await belt.invoke(
        f"core_memory_{edit.operation}",
        {
            "addition" if edit.operation == "append" else "block": edit.content.strip(),
            "reason": reason,
        },
    )
