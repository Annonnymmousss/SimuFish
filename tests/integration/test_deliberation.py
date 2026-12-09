"""Actual scoped SQL retrieval/core memory with typed proposals and no world effects."""

import json

import pytest
from app.agents.middleware import LLMPipeline
from app.core.config import Settings
from app.domain.memory import MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.infra.repositories.referee import RefereeRepository
from app.llm.registry import TASK_MODELS
from app.memory.packing import pack
from app.services.deliberation import DeliberationService
from app.services.personas import ScopedPersonaMemory
from app.services.referee import RefereeService
from langchain_core.messages import AIMessage

from tests.integration.test_belief_revision import ConstantEmbedder, observe
from tests.unit.test_deliberation import WAIT, capture_prompts, setup
from tests.unit.test_llm_router import build_router
from tests.unit.test_referee import buy


@pytest.mark.parametrize("buy_proposal", [False, True])
async def test_real_scoped_memories_feed_deliberation_without_resolving_world(
    database: Settings, monkeypatch: pytest.MonkeyPatch, buy_proposal: bool
):
    db = Database(database.database_url)
    try:
        run, _state, schedule = setup()
        if buy_proposal:
            schedule = schedule.model_copy(
                update={
                    "selections": tuple(s for s in schedule.selections if s.agent_id == "buyer_a")
                }
            )
        await RefereeService(db).initialize(run)
        async with db.session() as session:
            stored_run, snapshot = await RefereeRepository(session, run.run_id).load()
        embedder = ConstantEmbedder()
        evidence = {}
        for selection in schedule.selections:
            scope = MemoryScope(run_id=run.run_id, agent_id=selection.agent_id)
            memory = await observe(
                db,
                scope,
                f"MEMORY_ONLY_{scope.agent_id}",
                round_number=0,
                actor="seller",
                importance=10,
            )
            evidence[scope.agent_id] = memory
            async with db.session() as session:
                repo = MemoryRepository(session, scope)
                [vector] = await embedder.embed([memory.text])
                await repo.set_embeddings({memory.id: vector}, model=embedder.model)
                await repo.write_core_memory(f"CORE_ONLY_{scope.agent_id}", at_round=0)
                await session.commit()
        reply = WAIT
        if buy_proposal:
            tag = pack([evidence["buyer_a"]]).items[0].tag
            action = buy().model_copy(update={"citations": (tag,)})
            reply = AIMessage(content=json.dumps(action.model_dump(mode="json")))
        router, models = build_router(
            {TASK_MODELS["persona_turn"]: [reply]}, llm_mode="live", llm_failover=False
        )
        pipeline = LLMPipeline(router)
        prompts = capture_prompts(monkeypatch)

        def memory_for(scope):
            return ScopedPersonaMemory(db, pipeline, embedder, scope)

        result = await DeliberationService(pipeline, memory_for).deliberate(
            stored_run,
            snapshot,
            schedule,
            action_risks={"buyer_a": {"buy": 0.1}},
            questions={
                p.agent_id: f"Choose for {p.agent_id} using its goals"
                for p in run.world.agent_profiles
            },
        )
        assert result.failed_turns == 0
        assert len(result.turns) == len(schedule.selections)
        assert models[TASK_MODELS["persona_turn"]].calls == len(schedule.selections)
        for actor, prompt in prompts.items():
            assert f"CORE_ONLY_{actor}" in prompt and f"MEMORY_ONLY_{actor}" in prompt
            assert f"FEED_ONLY_{actor}" in prompt and f"GOAL_ONLY_{actor}" in prompt
            assert all(f"MEMORY_ONLY_{other}" not in prompt for other in evidence if other != actor)
            assert "NEVER_INSPECTOR" not in prompt
        # Each turn records the memories its own retrieval returned, scoped to it.
        for turn in result.turns:
            assert str(evidence[turn.agent_id].id) in {r.memory_id for r in turn.retrieved}
            assert all(
                r.memory_id != str(evidence[other].id)
                for r in turn.retrieved
                for other in evidence
                if other != turn.agent_id
            )
        if buy_proposal:
            assert result.request.actions[0].action.action == "buy"
            assert result.turns[0].evidence_ids == (str(evidence["buyer_a"].id),)
        # Even an admitted purchase is only a proposal: no cash/inventory/event effects.
        assert await RefereeService(db).state(run.run_id) == snapshot
        entries = await router.ledger.entries_for_run(run.run_id)
        assert {e.agent_id for e in entries} == {s.agent_id for s in schedule.selections}
    finally:
        await db.dispose()
