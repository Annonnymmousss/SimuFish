"""A reflected strategy is audited, survives replay, and reaches the next actual turn prompt."""

import json
import re
from uuid import uuid4

import pytest
from app.agents.graph.round import build_round_graph
from app.agents.graph.state import initial_state
from app.agents.middleware import LLMPipeline
from app.domain.memory import MemoryScope
from app.infra.db import Database
from app.infra.models import ToolCallRow, WorldRow
from app.infra.repositories.memories import MemoryRepository
from app.infra.repositories.semantic import WorldSemanticRepository
from app.services.memory import MemoryService
from app.services.semantic import SemanticMemoryService
from langchain_core.messages import AIMessage
from sqlalchemy import select

from tests.integration.test_belief_revision import ConstantEmbedder
from tests.integration.test_reflection import FixedRetriever, reply, seed
from tests.unit.test_llm_router import ScriptedModel, build_router
from tests.unit.test_round_graph import config


@pytest.fixture
async def db(database):
    handle = Database(database.database_url)
    yield handle
    await handle.dispose()


@pytest.fixture
async def world_id(db):
    identifier = uuid4()
    async with db.session() as session:
        session.add(
            WorldRow(
                id=identifier,
                scenario_id=uuid4(),
                build_id=uuid4(),
                version=1,
                entities=[{"name": "Beta"}],
                relationships=[],
                rules=[],
                approved_by="test",
            )
        )
        await session.commit()
    return identifier


async def test_reflection_updates_core_once_and_next_turn_receives_the_block(db, monkeypatch):
    scope = MemoryScope(run_id=uuid4(), agent_id="buyer_1")
    observations = await seed(db, scope, [("Beta lowered its quote twice when I waited.", 3, 9)])
    tag = observations[0].id.hex[:8]
    plans = []
    original = ScriptedModel.ainvoke

    async def invoke(self, messages, **kwargs):
        body = "\n".join(str(message.content) for message in messages)
        if "You maintain this actor's compact self-summary" in body:
            cites = re.findall(r"^([0-9a-f-]{36}):", body, re.MULTILINE)
            plans.append(cites)
            return AIMessage(
                content=json.dumps(
                    {
                        "operation": "append",
                        "content": "I will wait for Beta's next offer before buying.",
                        "reason": "Waiting has already produced concessions.",
                        "cites": cites[:1],
                    }
                )
            )
        return await original(self, messages, **kwargs)

    monkeypatch.setattr(ScriptedModel, "ainvoke", invoke)
    async with db.session() as session:
        await MemoryRepository(session, scope).write_core_memory(
            "I buy payroll software.", at_round=1
        )
        await session.commit()

    def pipeline():
        script = [
            reply({"questions": ["Did waiting help?", "What should I do next?"]}),
            reply(
                {
                    "insights": [
                        {
                            "text": "Waiting has already produced lower offers from Beta.",
                            "importance": 8,
                            "cites": [tag],
                        }
                    ]
                }
            ),
            reply(
                {
                    "insights": [
                        {
                            "text": "I should allow another offer before committing.",
                            "importance": 7,
                            "cites": [tag],
                        }
                    ]
                }
            ),
        ]
        router, _ = build_router({"gemini-3.5-flash-lite": script}, llm_mode="live")
        return LLMPipeline(router)

    for _ in range(2):
        await MemoryService(db, pipeline(), embedder=None).reflect(
            run_id=scope.run_id,
            agent_id=scope.agent_id,
            archetype="smb_buyer",
            round_number=4,
            retriever_for=lambda _: FixedRetriever(observations),
        )
    assert len(plans) == 1, "a replayed reflection does not plan another edit"
    worker = MemoryService(db, pipeline(), embedder=None)
    core = await worker.read_core_memory(run_id=scope.run_id, agent_id=scope.agent_id)
    assert core.block.count("next offer") == 1
    async with db.session() as session:
        [audit] = (
            (await session.execute(select(ToolCallRow).where(ToolCallRow.run_id == scope.run_id)))
            .scalars()
            .all()
        )
        assert audit.tool == "core_memory_append" and audit.ok
        assert plans[0][0] in audit.data["reason"]
        assert len(audit.data["block"]) <= 1000
    router, models = build_router(
        {
            "openai/gpt-oss-20b": [
                AIMessage(
                    content=json.dumps(
                        {"intent": "Waits for Beta's next offer.", "visibility": "private"}
                    )
                )
            ]
        },
        llm_mode="live",
    )
    run_config = config(agents=1, run_id=str(scope.run_id))
    run_config["agents"] = [scope.agent_id]
    result = await build_round_graph(LLMPipeline(router), core_memory_reader=worker).ainvoke(
        {**initial_state(run_config), "round": 4}
    )
    assert result["status"] == "completed"
    sent = "\n".join(str(message.content) for message in models["openai/gpt-oss-20b"].last_messages)
    assert core.block in sent, "the real default-turn path receives the maintained core block"


async def test_real_reflection_evidence_is_traceable_and_exportable_at_completion(db, world_id):
    run_id = uuid4()
    router, _ = build_router({}, llm_mode="live")
    lifecycle = SemanticMemoryService(db, LLMPipeline(router), embedder=None)
    await lifecycle.prepare_run(run_id=run_id, world_id=world_id, agents=["buyer_1"])
    scope = MemoryScope(run_id=run_id, agent_id="buyer_1")
    observations = await seed(db, scope, [("Beta lowered its quote after I waited.", 3, 9)])
    tag = observations[0].id.hex[:8]
    script = [
        reply({"questions": ["Did waiting help?", "What should I remember?"]}),
        *[
            reply({"insights": [{"text": text, "importance": 8, "cites": [tag]}]})
            for text in [
                "Waiting produced a lower offer from Beta.",
                "I can ask for time before accepting the next offer.",
            ]
        ],
    ]
    reflection_router, _ = build_router({"gemini-3.5-flash-lite": script}, llm_mode="live")
    reflections = await MemoryService(
        db, LLMPipeline(reflection_router), embedder=ConstantEmbedder()
    ).reflect(
        run_id=run_id,
        agent_id=scope.agent_id,
        archetype="smb_buyer",
        round_number=4,
        retriever_for=lambda _: FixedRetriever(observations),
        maintain_core=False,
    )
    assert reflections and all(not memory.source_event_ids for memory in reflections)
    async with db.session() as session:
        repository = MemoryRepository(session, scope)
        [query] = await ConstantEmbedder().embed(["Should I wait for a better offer?"])
        later = await repository.nearest(query, as_of_round=12)
        assert later and all(memory.kind == "reflection" for memory, _ in later)
        assert len(later) / len(reflections) == 1.0, (
            "100% of the two insights are retrievable later"
        )
        assert await repository.source_events(reflections[0].id) == ("ev_0",)
        assert (
            await MemoryRepository(
                session, MemoryScope(run_id=run_id, agent_id="seller_1")
            ).source_events(reflections[0].id)
            == ()
        )
    response = reply(
        {
            "facts": [
                {
                    "text": "In the prior run, waiting produced a lower offer.",
                    "importance": 8,
                    "cites": [str(reflections[0].id)],
                }
            ]
        }
    )
    router, _ = build_router({"gemini-3.5-flash-lite": [response]}, llm_mode="live")
    assert (
        await SemanticMemoryService(db, LLMPipeline(router), embedder=None).finish_run(
            run_id=run_id, world_id=world_id, agents=["buyer_1"], final_round=4
        )
        == 1
    )
    async with db.session() as session:
        batch = await WorldSemanticRepository(
            session, world_id=world_id, agent_id="buyer_1"
        ).from_run(run_id)
        assert batch is not None
        assert batch.facts[0].source_memory_ids == (reflections[0].id,)
        assert batch.facts[0].source_event_ids == ("ev_0",)
