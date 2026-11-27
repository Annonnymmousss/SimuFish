"""The runtime reads scoped SQL memories and persists trait-driven belief changes."""

from uuid import UUID

import pytest
from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory, Mechanisms, RouterPolicy, TurnContext
from app.core.config import Settings
from app.domain.memory import MemoryScope
from app.infra.db import Database
from app.infra.repositories.memories import MemoryRepository
from app.llm.registry import TASK_MODELS
from app.memory.contradiction import Verdict
from app.memory.packing import pack
from app.memory.retrieval import RetrievalRequest
from app.services.personas import ScopedPersonaMemory
from langchain_core.messages import AIMessage

from tests.integration.test_belief_revision import (
    ConstantEmbedder,
    ScriptedClassifier,
    hold,
    observe,
)
from tests.unit.test_llm_router import build_router
from tests.unit.test_personas import action_context, profile


async def test_scoped_runtime_revises_real_beliefs_with_skepticism(database: Settings) -> None:
    db = Database(database.database_url)
    try:
        deltas = []
        for index, skepticism in enumerate((0.0, 0.7)):
            scope = MemoryScope(run_id=UUID(int=100 + index), agent_id="investor_1")
            original = await hold(db, scope, confidence=0.6)
            evidence = await observe(
                db,
                scope,
                "Beta Payroll will hold its price above 1,000 INR.",
                round_number=3,
                importance=10,
            )
            foreign = MemoryScope(run_id=scope.run_id, agent_id="private_agent")
            secret = await observe(db, foreign, "PRIVATE unrelated contract", round_number=3)
            future = await observe(db, scope, "FUTURE undisclosed contract", round_number=9)
            embedder = ConstantEmbedder()
            for memory_scope, memories in ((scope, [evidence, future]), (foreign, [secret])):
                async with db.session() as session:
                    repo = MemoryRepository(session, memory_scope)
                    vectors = await embedder.embed([item.text for item in memories])
                    await repo.set_embeddings(
                        {item.id: vector for item, vector in zip(memories, vectors, strict=True)},
                        model=embedder.model,
                    )
                    await repo.write_core_memory("Back sustainable growth.", at_round=0)
                    await session.commit()
            tag = pack([evidence]).items[0].tag
            answer = AIMessage(
                content='{"action":"invest","reason":"Supported contract",'
                f'"citations":["{tag}"],'
                '"target":{"kind":"entity","id":"Beta Payroll"},"amount":"100.00"}'
            )
            router, models = build_router({TASK_MODELS["persona_turn"]: [answer]}, llm_mode="live")
            pipeline = LLMPipeline(router)
            memory = ScopedPersonaMemory(
                db,
                pipeline,
                embedder,
                scope,
                classifier=ScriptedClassifier(
                    Verdict(classification="supports", reason="The stated price is supported."),
                ),
            )
            agent = AgentFactory(pipeline).create(
                profile(skepticism=skepticism),
                memory,
                policy=RouterPolicy(max_repairs=0),
            )
            result = await agent.turn(
                TurnContext(
                    round_number=3,
                    question="Beta Payroll price contract",
                    action_risks={"invest": 0.1},
                    validation=action_context(3, scope),
                )
            )
            assert result.source == "model" and result.proposal.action == "invest"
            assert result.evidence_ids == (str(evidence.id),)
            assert len(result.belief_changes) == 1
            async with db.session() as session:
                [persisted] = await MemoryRepository(session, scope).beliefs()
            deltas.append(persisted.confidence - original.confidence)
            assert persisted.evidence_memory_ids == (evidence.id,)
            prompt = str(models[TASK_MODELS["persona_turn"]].last_messages)
            assert "PRIVATE" not in prompt and "FUTURE" not in prompt
            assert "Back sustainable growth" in prompt
        assert deltas[0] > deltas[1] > 0
    finally:
        await db.dispose()


async def test_social_trait_changes_real_retrieval_order(database: Settings) -> None:
    """Trust can reorder nearby candidates without overwhelming relevance."""
    db = Database(database.database_url)
    try:
        scope = MemoryScope(run_id=UUID(int=200), agent_id="investor_1")
        memories = [
            await observe(
                db,
                scope,
                f"Beta Payroll contract offer {index}",
                round_number=1,
                actor=f"source_{index}",
                importance=10,
            )
            for index in range(5)
        ]
        embedder = ConstantEmbedder()
        async with db.session() as session:
            repository = MemoryRepository(session, scope)
            vectors = await embedder.embed([item.text for item in memories])
            await repository.set_embeddings(
                {item.id: vector for item, vector in zip(memories, vectors, strict=True)},
                model=embedder.model,
            )
            await session.commit()
        router, _ = build_router({}, llm_mode="live")
        memory = ScopedPersonaMemory(db, LLMPipeline(router), embedder, scope)
        request = RetrievalRequest("Beta Payroll contract", as_of_round=1)
        zero = Mechanisms.from_profile(profile(herd_bias=0), RouterPolicy()).weights
        high = Mechanisms.from_profile(profile(herd_bias=1), RouterPolicy()).weights
        baseline = await memory.recall(request, weights=zero, trust={})
        # Assign trust once, then keep it identical across the two trait settings.
        favored = baseline[1].memory
        trust = {str(item.provenance["actor_id"]): 0.0 for item in memories}
        trust[str(favored.provenance["actor_id"])] = 1.0
        low_ranked = await memory.recall(request, weights=zero, trust=trust)
        high_ranked = await memory.recall(request, weights=high, trust=trust)
        assert low_ranked[0].memory.id == baseline[0].memory.id
        assert high_ranked[0].memory.id == favored.id
        assert high_ranked[0].components["social"] == 1.0
    finally:
        await db.dispose()


async def test_historical_turn_cannot_revise_future_belief_state(database: Settings) -> None:
    db = Database(database.database_url)
    try:
        scope = MemoryScope(run_id=UUID(int=300), agent_id="investor_1")
        original = await hold(db, scope)  # Already updated in round 2.
        router, models = build_router({}, llm_mode="live")
        memory = ScopedPersonaMemory(db, LLMPipeline(router), ConstantEmbedder(), scope)
        agent = AgentFactory(LLMPipeline(router)).create(profile(), memory)
        with pytest.raises(ValueError, match="belief state is newer"):
            await agent.turn(
                TurnContext(round_number=1, question="Invest?", validation=action_context(1, scope))
            )
        assert not models
        async with db.session() as session:
            [persisted] = await MemoryRepository(session, scope).beliefs()
        assert persisted == original
    finally:
        await db.dispose()


async def test_rejected_proposal_uses_real_memory_write_path_privately_and_replays_once(
    database: Settings,
) -> None:
    from app.domain.actions import Wait
    from app.domain.events import Event

    from tests.integration.test_memory_write_path import writer_over
    from tests.unit.test_personas import INVEST, WAIT

    db = Database(database.database_url)
    try:
        scope = MemoryScope(run_id=UUID(int=400), agent_id="investor_1")
        bad = AIMessage(content=str(INVEST.content).replace('"100.00"', '"1001.00"'))
        router, _ = build_router({TASK_MODELS["persona_turn"]: [bad, WAIT]}, llm_mode="live")
        pipeline = LLMPipeline(router)
        memory = ScopedPersonaMemory(db, pipeline, ConstantEmbedder(), scope)
        agent = AgentFactory(pipeline).create(profile(), memory)
        state = action_context(0, scope)
        before = state.model_dump_json()
        result = await agent.turn(
            TurnContext(
                round_number=0,
                question="Should we invest?",
                action_risks={"invest": 0.1},
                validation=state,
            )
        )
        assert result.source == "repair" and isinstance(result.proposal, Wait)
        [rejection] = result.rejections
        assert rejection.payload["code"] == "unaffordable"
        assert Event.model_validate_json(rejection.model_dump_json()) == rejection
        assert state.model_dump_json() == before
        roster = {item.agent_id: item.archetype for item in state.world.agent_profiles}
        for _ in range(2):
            async with db.session() as session:
                await writer_over(session).write_round(
                    run_id=scope.run_id,
                    round_number=0,
                    events=result.rejections,
                    roster=roster,
                )
                await session.commit()
        async with db.session() as session:
            [stored] = await MemoryRepository(session, scope).open_memories()
            assert stored.source_event_ids == (rejection.id,)
            assert "Insufficient budget" in stored.text
            other = MemoryScope(run_id=scope.run_id, agent_id="seller_1")
            assert await MemoryRepository(session, other).count() == 0
    finally:
        await db.dispose()
