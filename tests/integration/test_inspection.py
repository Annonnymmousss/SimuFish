"""Agent inspectors on real Postgres: scope, paging, read-only previews (13.3)."""

from uuid import uuid4

import httpx
import pytest
from app.agents.personas import Mechanisms, RouterPolicy
from app.api.exception_handlers import register_exception_handlers
from app.api.v1.agents import router
from app.core.errors import DomainValidationError, NotFoundError
from app.memory.scoring import RetrievalWeights
from app.services.inspection import AgentInspectionService
from fastapi import FastAPI

from tests.integration import test_run_controls
from tests.integration.test_analyst import completed
from tests.integration.test_interrogation import remember

env = test_run_controls.env


async def test_agent_snapshot_names_profile_state_and_deliberation_weights(env):
    runs, report = await completed(env)
    run_id = report.run.run_id
    service = AgentInspectionService(runs)
    # The scripted run already wrote some memories of its own.
    before = (await service.agent(run_id, "seller")).memory_count
    await remember(runs, run_id)
    agent = await service.agent(run_id, "seller")
    profile = next(p for p in report.run.world.agent_profiles if p.agent_id == "seller")
    assert agent.profile == profile
    assert agent.memory_count == before + 1 and agent.final_round == 3
    assert agent.core.agent_id == "seller" and agent.beliefs == ()
    assert agent.retrieval == "degraded_recency"
    assert agent.weights == Mechanisms.from_profile(profile, RouterPolicy()).weights.model_dump()
    # With an embedding model the same agent reports hybrid retrieval: the route
    # once built the service without its embedder and always said "degraded".
    embedded = AgentInspectionService(runs, embedder=object())  # type: ignore[arg-type]
    assert (await embedded.agent(run_id, "seller")).retrieval == "hybrid"
    with pytest.raises(NotFoundError):
        await service.agent(run_id, "nobody")
    await runs.close()


async def test_memory_pages_are_scoped_ordered_and_filterable(env):
    runs, report = await completed(env)
    run_id = report.run.run_id
    service = AgentInspectionService(runs)
    before = (await service.memories(run_id, "seller", offset=0, limit=100, kind=None)).total
    for n in (4, 5, 6):
        await remember(runs, run_id, round_number=n, text=f"Seller note {n}")
    await remember(runs, run_id, "buyer_a", round_number=9, text="Not the seller's")
    await remember(runs, uuid4(), round_number=9, text="Another run entirely")
    first = await service.memories(run_id, "seller", offset=0, limit=2, kind=None)
    rest = await service.memories(run_id, "seller", offset=2, limit=100, kind=None)
    assert first.total == rest.total == before + 3
    # Newest round first, pages contiguous, nothing from another agent or run.
    assert [m.text for m in first.items] == ["Seller note 6", "Seller note 5"]
    assert rest.items[0].text == "Seller note 4"
    assert len(first.items + rest.items) == before + 3
    assert {m.agent_id for m in first.items + rest.items} == {"seller"}
    assert {m.run_id for m in first.items + rest.items} == {run_id}
    rounds = [m.round for m in first.items + rest.items]
    assert rounds == sorted(rounds, reverse=True)
    none = await service.memories(run_id, "seller", offset=0, limit=10, kind="reflection")
    assert none.total == 0 and none.items == ()
    await runs.close()


async def test_preview_uses_agent_retrieval_without_side_effects_or_future(env):
    runs, report = await completed(env)
    run_id = report.run.run_id
    past = await remember(runs, run_id, round_number=1, text="Rival cut prices")
    later = await remember(runs, run_id, round_number=3, valid_from=3, text="Later news")
    service = AgentInspectionService(runs)
    preview = await service.preview(
        run_id,
        "seller",
        query="prices",
        as_of_round=2,
        weights=RetrievalWeights(relevance=0.0, recency=1.0),
        limit=5,
    )
    ids = [hit.memory.id for hit in preview.hits]
    assert past.id in ids and later.id not in ids
    assert all(hit.memory.round <= 2 for hit in preview.hits)
    assert preview.retrieval == "degraded_recency" and preview.as_of_round == 2
    page = await service.memories(run_id, "seller", offset=0, limit=10, kind=None)
    stored = {m.id: m for m in page.items}
    assert stored[past.id].access_count == 0 and stored[past.id].last_accessed_round is None
    with pytest.raises(DomainValidationError):
        await service.preview(
            run_id, "seller", query="x", as_of_round=4, weights=RetrievalWeights(), limit=5
        )
    await runs.close()


async def test_routes_validate_and_serve_the_inspectors(env):
    runs, report = await completed(env)
    run_id = report.run.run_id
    service = AgentInspectionService(runs)
    before = (await service.agent(run_id, "seller")).memory_count
    await remember(runs, run_id)
    app = FastAPI()
    app.state.db, app.state.runs = runs.db, runs
    app.include_router(router, prefix="/api/v1")
    register_exception_handlers(app)
    base = f"/api/v1/runs/{run_id}/agents"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get(f"{base}/seller")).json()["memory_count"] == before + 1
        assert (await client.get(f"{base}/nobody")).status_code == 404
        page = await client.get(f"{base}/seller/memories", params={"limit": 1})
        assert page.json()["total"] == before + 1 and len(page.json()["items"]) == 1
        assert (
            await client.get(f"{base}/seller/memories", params={"limit": 101})
        ).status_code == 422
        preview = f"{base}/seller/retrieval-preview"
        ok = await client.post(preview, json={"query": "launch code", "as_of_round": 1})
        assert ok.status_code == 200 and 1 <= len(ok.json()["hits"]) <= 8
        zero = {"relevance": 0, "recency": 0, "importance": 0, "social": 0, "redundancy": 0}
        rejected = await client.post(
            preview, json={"query": "x", "as_of_round": 1, "weights": zero}
        )
        assert rejected.status_code == 422
    await runs.close()
