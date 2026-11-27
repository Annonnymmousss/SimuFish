"""Code resolution followed by one live/recorded, non-authoritative narrative."""

from app.agents.middleware import LLMPipeline
from app.agents.narration import narrate
from app.domain.referee import initial_state, resolve_round

from tests.unit.test_referee import RUN_ID, buy, config, request


async def test_resolved_outcome_can_be_narrated_without_changing_state(
    pipeline: LLMPipeline,
) -> None:
    setup = config()
    result = resolve_round(setup, initial_state(setup), request(("buyer_a", buy())))
    original = result.model_dump_json()
    narration = await narrate(pipeline, run_id=RUN_ID, event=result.events[0])
    assert narration.text and not any(c.isdigit() for c in narration.text)
    assert narration.text != "The event records the code-resolved outcome."
    assert result.model_dump_json() == original
    assert result.state.balances["buyer_a"]["budget"] == 90
