"""Optional prose about immutable code-resolved events, outside the transaction."""

from uuid import UUID

from pydantic import Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import run_structured
from app.domain.actions import Payload
from app.domain.events import Event
from app.llm.budget import call_context
from app.llm.errors import CacheMissError, LLMError


class Narration(Payload):
    text: str = Field(min_length=1, max_length=300)


async def narrate(pipeline: LLMPipeline, *, run_id: UUID, event: Event) -> Narration:
    """Return commentary only. It cannot replace the event or any receipt value."""
    fallback = Narration(text="The event records the code-resolved outcome.")
    prompts = PromptRegistry()

    def no_numbers(value: Narration) -> list[str]:
        return (
            ["Use qualitative prose only; the code event owns every number."]
            if any(char.isdigit() for char in value.text)
            else []
        )

    try:
        with call_context(run_id=run_id, agent_id=event.actor_id, round=event.round):
            result = await run_structured(
                pipeline,
                task="narration",
                prompt=prompts.render("referee.narrate", facts=event.model_dump_json()),
                output=Narration,
                checks=(no_numbers,),
                fallback=lambda: fallback,
                max_repairs=1,
                max_output_tokens=1024,
                seed=0,
                temperature=0,
            )
        return (
            fallback if result.response is not None and result.response.truncated else result.value
        )
    except CacheMissError:
        raise
    except LLMError:
        return fallback
