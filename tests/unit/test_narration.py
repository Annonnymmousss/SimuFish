"""Narrative output cannot mutate the code receipt or introduce arithmetic."""

import pytest
from app.agents.middleware import LLMPipeline
from app.agents.narration import narrate
from app.domain.referee import initial_state, resolve_round
from app.llm.cache import InMemoryCacheStore, ResponseCache
from app.llm.errors import CacheMissError
from app.llm.registry import TASK_MODELS
from langchain_core.messages import AIMessage

from tests.unit.test_llm_router import build_router
from tests.unit.test_referee import RUN_ID, buy, config, request


async def test_narration_is_separate_and_does_not_rewrite_any_resolved_number() -> None:
    setup = config()
    result = resolve_round(setup, initial_state(setup), request(("buyer_a", buy())))
    frozen = result.model_dump_json()
    router, _ = build_router(
        {
            TASK_MODELS["narration"]: [
                AIMessage(content='{"text":"The budget is now 9999"}'),
                AIMessage(
                    content='{"text":"The buyer secured capacity and the supplier made a sale."}'
                ),
            ]
        },
        llm_mode="live",
    )
    text = await narrate(LLMPipeline(router), run_id=RUN_ID, event=result.events[0])
    assert "buyer" in text.text and not any(c.isdigit() for c in text.text)
    assert result.model_dump_json() == frozen
    [first, second] = await router.ledger.entries_for_run(RUN_ID)
    assert first.task == second.task == "narration"
    assert first.agent_id == "buyer_a" and second.structured_attempt == 2


async def test_missing_narration_recording_is_not_disguised_as_success() -> None:
    setup = config()
    event = resolve_round(setup, initial_state(setup), request(("buyer_a", buy()))).events[0]
    router, _ = build_router({}, llm_mode="replay_only", llm_failover=False)
    router._cache = ResponseCache("replay_only", InMemoryCacheStore())
    with pytest.raises(CacheMissError):
        await narrate(LLMPipeline(router), run_id=RUN_ID, event=event)
