"""Real database tests for opt-in carry-over, privacy, snapshots and replay."""

from __future__ import annotations

import asyncio
import json
from uuid import UUID, uuid4

import pytest
from app.agents.graph.round import build_round_graph
from app.agents.graph.state import initial_state
from app.agents.middleware import LLMPipeline
from app.domain.memory import Memory, MemoryScope, dedupe_key
from app.infra.db import Database
from app.infra.models import RunMemorySeedRow, WorldRow
from app.infra.repositories.memories import MemoryRepository
from app.infra.repositories.semantic import WorldSemanticRepository
from app.services.semantic import SemanticMemoryService
from langchain_core.messages import AIMessage

from tests.unit.test_llm_router import build_router
from tests.unit.test_round_graph import config

MODEL = "gemini-3.5-flash-lite"
AGENTS = ["buyer", "seller"]


@pytest.fixture
async def db(database):
    database_handle = Database(database.database_url)
    yield database_handle
    await database_handle.dispose()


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
                entities=[{"id": "beta", "name": "Beta"}],
                relationships=[],
                rules=[],
                agent_profiles=[],
                approved_by="test",
            )
        )
        await session.commit()
    return identifier


class Embedder:
    model = "test-semantic-embedder"

    async def embed(self, texts):
        return [[1.0, *([0.0] * 383)] for _ in texts]


def service(db, script=(), *, embedder=None):
    router, _ = build_router({MODEL: list(script)}, llm_mode="live")
    return SemanticMemoryService(db, LLMPipeline(router), embedder=embedder)


async def seed(
    db, run_id, agent="buyer", *, kind="reflection", round_number=2, events=("old_event",)
):
    text = f"{agent} learned that support mattered more than price in this run."
    memory = Memory(
        id=uuid4(),
        run_id=run_id,
        agent_id=agent,
        kind=kind,
        text=text,
        importance=8,
        round=round_number,
        valid_from=round_number,
        source_event_ids=events,
        dedupe_key=dedupe_key(agent, events, text),
    )
    async with db.session() as session:
        await MemoryRepository(session, memory.scope).add([memory])
        await session.commit()
    return memory


async def rows(db, run_id, agent="buyer"):
    async with db.session() as session:
        return await MemoryRepository(session, MemoryScope(run_id=run_id, agent_id=agent)).as_of(0)


async def completed(db, world_id, *, agents=AGENTS):
    run_id = uuid4()
    await service(db).prepare_run(run_id=run_id, world_id=world_id, agents=agents)
    memories = [await seed(db, run_id, agent) for agent in agents]
    script = [
        AIMessage(
            content=json.dumps(
                {
                    "facts": [
                        {
                            "text": f"Previously, {memory.agent_id} valued support above price.",
                            "importance": 8,
                            "cites": [str(memory.id)],
                        }
                    ]
                }
            )
        )
        for memory in sorted(memories, key=lambda memory: memory.agent_id)
    ]
    worker = service(db, script)
    assert await worker.finish_run(
        run_id=run_id, world_id=world_id, agents=agents, final_round=2
    ) == len(agents)
    return run_id


async def test_default_off_imports_zero_rows_even_with_world_learning(db, world_id):
    await completed(db, world_id)
    run_id = uuid4()
    assert await service(db).prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS) == 0
    assert await rows(db, run_id) == []
    assert await rows(db, run_id, "seller") == []


async def test_on_imports_only_same_world_and_owner_with_separate_prior_provenance(db, world_id):
    source_run = await completed(db, world_id)
    run_id = uuid4()
    worker = service(db, embedder=Embedder())
    assert (
        await worker.prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS, carry_memory=True)
        == 2
    )
    for agent in AGENTS:
        imported = await rows(db, run_id, agent)
        assert len(imported) == 1
        memory = imported[0]
        assert memory.kind == "semantic"
        assert memory.round == memory.valid_from == 0
        assert memory.agent_id == agent
        assert memory.text.startswith("Prior simulation learning:")
        assert memory.source_event_ids == (), "old events must not impersonate current-run events"
        assert memory.provenance["source_run_id"] == str(source_run)
        assert memory.provenance["source_event_ids"] == ["old_event"]
        assert len(memory.provenance["source_memory_ids"]) == 1
        async with db.session() as session:
            hits = await MemoryRepository(session, memory.scope).nearest(
                (await Embedder().embed(["support"]))[0],
                as_of_round=0,
            )
        assert [hit.id for hit, _ in hits] == [memory.id], "carried memory is retrievable"


async def test_other_world_and_new_agent_get_no_learning(db, world_id):
    await completed(db, world_id)
    async with db.session() as session:
        other = WorldRow(
            id=uuid4(),
            scenario_id=uuid4(),
            build_id=uuid4(),
            version=1,
            entities=[{"name": "Gamma"}],
            relationships=[],
            rules=[],
            approved_by="test",
        )
        session.add(other)
        await session.commit()
    for world, agents in [(other.id, AGENTS), (world_id, ["new_agent"])]:
        run_id = uuid4()
        assert (
            await service(db).prepare_run(
                run_id=run_id, world_id=world, agents=agents, carry_memory=True
            )
            == 0
        )
        assert await rows(db, run_id, agents[0]) == []


@pytest.mark.parametrize("carry", [True, False])
async def test_empty_start_is_frozen_even_after_another_run_finishes(db, world_id, carry):
    worker = service(db)
    run_id = uuid4()
    await worker.prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS, carry_memory=carry)
    await completed(db, world_id)
    assert (
        await worker.prepare_run(
            run_id=run_id, world_id=world_id, agents=AGENTS, carry_memory=carry
        )
        == 0
    )
    assert await rows(db, run_id) == []


async def test_concurrent_starts_create_one_import_and_one_manifest(db, world_id):
    await completed(db, world_id)
    run_id = uuid4()
    worker = service(db)
    results = await asyncio.gather(
        *[
            worker.prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS, carry_memory=True)
            for _ in range(2)
        ]
    )
    assert sorted(results) == [0, 2]
    assert len(await rows(db, run_id)) == 1
    async with db.session() as session:
        assert len((await session.get(RunMemorySeedRow, run_id)).batch_ids) == 2


async def test_start_configuration_cannot_change(db, world_id):
    worker, run_id = service(db), uuid4()
    await worker.prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS)
    with pytest.raises(ValueError, match="cannot change"):
        await worker.prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS, carry_memory=True)
    with pytest.raises(ValueError, match="immutable"):
        await worker.prepare_run(run_id=run_id, world_id=uuid4(), agents=AGENTS)
    with pytest.raises(ValueError, match="immutable"):
        await worker.prepare_run(run_id=run_id, world_id=world_id, agents=["buyer"])


async def test_replayed_completion_does_not_redistil_or_publish_duplicates(db, world_id):
    run_id = await completed(db, world_id)
    # No scripted model responses: a second distillation would fail this test.
    assert (
        await service(db).finish_run(run_id=run_id, world_id=world_id, agents=AGENTS, final_round=2)
        == 0
    )
    with pytest.raises(ValueError, match="final round"):
        await service(db).finish_run(run_id=run_id, world_id=world_id, agents=AGENTS, final_round=3)


async def test_inherited_and_future_and_uncitable_memories_are_not_exported(db, world_id):
    worker, run_id = service(db), uuid4()
    await worker.prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS)
    await seed(db, run_id, kind="semantic")
    await seed(db, run_id, round_number=9, events=("future",))
    await seed(db, run_id, events=())
    assert (
        await worker.finish_run(run_id=run_id, world_id=world_id, agents=AGENTS, final_round=2) == 0
    )
    async with db.session() as session:
        batch = await WorldSemanticRepository(
            session, world_id=world_id, agent_id="buyer"
        ).from_run(run_id)
        assert batch is not None
        assert batch.facts == ()


async def test_start_requires_an_approved_world_and_pristine_run(db, world_id):
    with pytest.raises(ValueError, match="approved world"):
        await service(db).prepare_run(run_id=uuid4(), world_id=uuid4(), agents=AGENTS)
    run_id = uuid4()
    await seed(db, run_id)
    with pytest.raises(ValueError, match="before writing"):
        await service(db).prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS)


async def test_failed_embedding_rolls_back_import_and_manifest(db, world_id):
    await completed(db, world_id)

    class BrokenEmbedder(Embedder):
        async def embed(self, texts):
            raise RuntimeError("embedding unavailable")

    run_id = uuid4()
    with pytest.raises(RuntimeError, match="embedding unavailable"):
        await service(db, embedder=BrokenEmbedder()).prepare_run(
            run_id=run_id,
            world_id=world_id,
            agents=AGENTS,
            carry_memory=True,
        )
    assert await rows(db, run_id) == []
    async with db.session() as session:
        assert await session.get(RunMemorySeedRow, run_id) is None
    assert (
        await service(db).prepare_run(
            run_id=run_id, world_id=world_id, agents=AGENTS, carry_memory=True
        )
        == 2
    )


async def test_nonempty_snapshot_cannot_grow_on_replay(db, world_id):
    first = await completed(db, world_id)
    worker, run_id = service(db), uuid4()
    await worker.prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS, carry_memory=True)
    before = await rows(db, run_id)
    await completed(db, world_id)
    assert (
        await worker.prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS, carry_memory=True)
        == 0
    )
    assert await rows(db, run_id) == before
    assert before[0].provenance["source_run_id"] == str(first)


async def test_empty_batches_do_not_evict_useful_learning_and_import_is_bounded(db, world_id):
    for _ in range(5):
        await completed(db, world_id, agents=["buyer"])
    for _ in range(4):
        empty_run = uuid4()
        worker = service(db)
        await worker.prepare_run(run_id=empty_run, world_id=world_id, agents=["buyer"])
        await worker.finish_run(
            run_id=empty_run, world_id=world_id, agents=["buyer"], final_round=2
        )
    run_id = uuid4()
    assert (
        await service(db).prepare_run(
            run_id=run_id, world_id=world_id, agents=["buyer"], carry_memory=True
        )
        == 4
    )
    assert len(await rows(db, run_id)) == 4


async def test_completion_is_serialised_and_requires_a_prepared_identity(db, world_id):
    worker, run_id = service(db), uuid4()
    with pytest.raises(ValueError, match="prepare the run"):
        await worker.finish_run(run_id=run_id, world_id=world_id, agents=AGENTS, final_round=2)
    await worker.prepare_run(run_id=run_id, world_id=world_id, agents=AGENTS)
    with pytest.raises(ValueError, match="completed round"):
        await worker.finish_run(run_id=run_id, world_id=world_id, agents=AGENTS, final_round=0)
    assert await asyncio.gather(
        *[
            worker.finish_run(run_id=run_id, world_id=world_id, agents=AGENTS, final_round=2)
            for _ in range(2)
        ]
    ) == [0, 0]
    async with db.session() as session:
        for agent in AGENTS:
            assert (
                await WorldSemanticRepository(session, world_id=world_id, agent_id=agent).from_run(
                    run_id
                )
                is not None
            )


async def test_round_graph_carries_learning_to_next_run_and_accounts_for_distillation(db, world_id):
    run_id = uuid4()
    memory = Memory(
        id=uuid4(),
        run_id=run_id,
        agent_id="buyer",
        kind="observation",
        text="The buyer chose support over price in this simulation.",
        importance=8,
        round=1,
        valid_from=1,
        source_event_ids=("run_a_event",),
        dedupe_key="graph_source",
    )
    response = AIMessage(
        content=json.dumps(
            {
                "facts": [
                    {
                        "text": "In the prior run the buyer chose support over price.",
                        "importance": 8,
                        "cites": [str(memory.id)],
                    }
                ]
            }
        )
    )
    router, _ = build_router({MODEL: [response]}, llm_mode="live")
    pipeline = LLMPipeline(router)
    lifecycle = SemanticMemoryService(db, pipeline, embedder=Embedder())

    async def first_turn(state):
        async with db.session() as session:
            await MemoryRepository(session, memory.scope).add([memory])
            await session.commit()
        return {}

    run_config = config(agents=1, run_id=str(run_id))
    run_config["world_id"], run_config["agents"] = str(world_id), ["buyer"]
    result = await build_round_graph(pipeline, turn=first_turn, semantic_memory=lifecycle).ainvoke(
        initial_state(run_config)
    )
    assert result["status"] == "completed"
    assert result["tokens_spent"] > 0, "end-of-run distillation belongs to the source run"

    async def next_turn(state):
        carried = await rows(db, state["run_id"])
        assert len(carried) == 1
        assert carried[0].provenance["source_run_id"] == str(run_id)
        return {}

    next_config = run_config.copy()
    next_config["run_id"] = str(uuid4())
    next_config["carry_memory"] = True
    result = await build_round_graph(pipeline, turn=next_turn, semantic_memory=lifecycle).ainvoke(
        initial_state(next_config)
    )
    assert result["status"] == "completed"
    async with db.session() as session:
        batch = await WorldSemanticRepository(
            session, world_id=world_id, agent_id="buyer"
        ).from_run(UUID(next_config["run_id"]))
        assert batch is not None and batch.facts == (), "no recursive export of inherited knowledge"
