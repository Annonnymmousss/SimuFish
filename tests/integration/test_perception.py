"""Perception over a restarted, persisted referee snapshot and the real LLM pipeline."""

import json

from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.domain.perception import PerceptionConfig
from app.infra.db import Database
from app.infra.repositories.referee import RefereeRepository
from app.services.perception import PerceptionService
from app.services.referee import RefereeService
from langchain_core.messages import AIMessage

from tests.unit.test_llm_router import build_router
from tests.unit.test_perception import event
from tests.unit.test_referee import RUN_ID, buy, config, request


async def test_committed_outcomes_and_private_observations_survive_restart(database: Settings):
    db = Database(database.database_url)
    try:
        run = config().model_copy(
            update={
                "initial_events": (
                    event("public"),
                    *(event(f"own-{i}", actor="buyer_a", visibility="private") for i in range(5)),
                    event("NEVER_SEE_SELLER_PRIVATE", visibility="private"),
                )
            }
        )
        referee = RefereeService(db)
        await referee.initialize(run)
        resolved = await referee.resolve(request(("buyer_a", buy())))
        assert resolved.events[0].visibility == "dm"
        await db.dispose()
        async with db.session() as session:
            restored_run, state = await RefereeRepository(session, RUN_ID).load()
        assert state == resolved.state
        router, models = build_router(
            {
                "gemini-3.5-flash-lite": [
                    AIMessage(
                        content=json.dumps(
                            {"summary": "I observed the seller quote 100 INR.", "kept": ["100 INR"]}
                        )
                    )
                ]
            },
            llm_mode="live",
            llm_failover=False,
        )
        perception = PerceptionService(LLMPipeline(router), config=PerceptionConfig(max_items=2))
        buyer = await perception.for_agent(restored_run, state, agent_id="buyer_a")
        outsider = await perception.for_agent(restored_run, state, agent_id="buyer_b")
        assert buyer.summary is not None and buyer.summary.event_count == 6
        assert [e.id for e in buyer.recent] == [resolved.events[0].id]
        assert [e.id for e in outsider.recent] == ["public"]
        assert outsider.summary is None
        assert "own-" not in outsider.render()
        assert "NEVER_SEE_SELLER_PRIVATE" not in buyer.render()
        model = models["gemini-3.5-flash-lite"]
        assert model.calls == 1
        prompt = "\n".join(str(m.content) for m in model.last_messages)
        assert "NEVER_SEE_SELLER_PRIVATE" not in prompt
        assert "NEVER_SEND_PAYLOAD" not in prompt
        entries = await router.ledger.entries_for_run(RUN_ID)
        assert entries and all(e.agent_id == "buyer_a" and e.task == "reflection" for e in entries)
        # Reading/building context creates no new event or consumed-action cursor.
        assert await RefereeService(db).state(RUN_ID) == resolved.state
        # The prior round's resolved outcome remains new to an agent who acted in it.
        next_feed = await perception.for_agent(
            restored_run, state, agent_id="buyer_a", last_action_round=1
        )
        assert next_feed.summary is None
        assert [e.id for e in next_feed.recent] == [resolved.events[0].id]
    finally:
        await db.dispose()
