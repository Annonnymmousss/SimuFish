"""Provenance is persisted, validated at runtime and exposed through the run API."""

from uuid import uuid4

import httpx
import pytest
from app.agents.graph.checkpointer import checkpointer
from app.api.exception_handlers import register_exception_handlers
from app.api.v1.runs import router
from app.core.errors import ConflictError, ProvenanceConflictError
from app.domain.halting import HaltingConfig
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.infra.models import ManagedRunRow
from fastapi import FastAPI

from tests.integration.test_broadcast import pipeline_for
from tests.integration.test_run_controls import manager
from tests.unit.test_referee import RUN_ID, config


@pytest.fixture
async def env(database):
    db = Database(database.database_url)
    pipeline, models = pipeline_for(db)
    bus = RunEventBus()
    async with checkpointer(database) as saver:
        try:
            yield db, pipeline, models, bus, saver
        finally:
            bus.close()
            await db.dispose()


async def test_registration_freezes_actual_models_prompts_mechanisms_and_hash(env):
    service = manager(env)
    await service.register(config())
    saved = await service.provenance(RUN_ID)
    assert saved.config_hash == saved.config.config_hash
    assert saved.config.world["version"] == config().world.version
    assert saved.config.model_routes["persona_turn"][0]["provider"] == "groq"
    assert saved.config.prompt_versions["persona.turn"]
    assert saved.config.personas
    assert saved.config.memory["carry_memory"] is False
    assert "google_api_key" not in saved.model_dump_json()
    assert "database_url" not in saved.model_dump_json()
    assert (await service.inspect(RUN_ID)).config_hash == saved.config_hash
    await service.register(config())
    # Different run IDs do not alter the experiment's config identity.
    other = config().model_copy(update={"run_id": uuid4()})
    await service.register(other)
    assert not (await service.compare(RUN_ID, other.run_id, ())).differences


async def test_diff_api_and_comparison_reject_unrelated_or_broad_declarations(env):
    service = manager(env)
    await service.register(config(), halting=HaltingConfig(max_rounds=2))
    other = config().model_copy(update={"run_id": uuid4()})
    await service.register(other, halting=HaltingConfig(max_rounds=3))
    app = FastAPI()
    app.state.runs = service
    register_exception_handlers(app)
    app.include_router(router, prefix="/api/v1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        base = f"/api/v1/runs/{RUN_ID}"
        assert (await client.get(f"{base}/config")).status_code == 200
        diff = await client.get(f"{base}/config/diff/{other.run_id}")
        assert [d["path"] for d in diff.json()["differences"]] == ["/halting/max_rounds"]
        for declared in [[], ["/halting"], ["/halting/max_rounds", "/seed"]]:
            response = await client.post(
                f"{base}/compare/{other.run_id}", json={"declared_paths": declared}
            )
            assert response.status_code == 409
        response = await client.post(
            f"{base}/compare/{other.run_id}", json={"declared_paths": ["/halting/max_rounds"]}
        )
        assert response.status_code == 200
        assert (await client.get(f"/api/v1/runs/{uuid4()}/config")).status_code == 404


async def test_runtime_drift_pauses_without_calls_resume_rejects_and_cancel_still_works(env):
    service = manager(env)
    await service.register(config())
    original = await service.provenance(RUN_ID)
    service.memory_runtime["retrieval"] = "changed"
    # Drive must stop, not retry this mismatch as an ownership handoff forever.
    with pytest.raises(ProvenanceConflictError):
        await service._drive(RUN_ID)
    assert env[1].router.ledger is not None
    assert not await env[1].router.ledger.entries_for_run(RUN_ID)
    report = await service.report(RUN_ID)
    assert report.execution.status == "paused" and not report.trace
    assert await service.provenance(RUN_ID) == original
    with pytest.raises(ProvenanceConflictError):
        await service.request(RUN_ID, "running")
    await service.request(RUN_ID, "cancelled")
    task = service._tasks.get(RUN_ID)
    if task:
        await task
    assert (await service.report(RUN_ID)).execution.status == "cancelled"
    await service.close()


@pytest.mark.parametrize("missing", [False, True])
async def test_corrupt_or_historical_provenance_fails_closed(env, missing):
    service = manager(env)
    await service.register(config())
    async with env[0].session() as session:
        row = await session.get(ManagedRunRow, RUN_ID)
        row.config_hash = None if missing else "0" * 64
        if missing:
            row.config = None
        await session.commit()
    with pytest.raises(ConflictError):
        await service.provenance(RUN_ID)
    with pytest.raises(ConflictError):
        await service.work(RUN_ID)
    assert not (await service.report(RUN_ID)).trace


async def test_policy_drift_cannot_reregister_and_restoring_policy_can_resume(env):
    service = manager(env)
    await service.register(config(), halting=HaltingConfig(max_rounds=1))
    service.memory_runtime["embedding_model"] = "different"
    with pytest.raises(ConflictError, match="immutable"):
        await service.register(config(), halting=HaltingConfig(max_rounds=1))
    with pytest.raises(ProvenanceConflictError):
        await service.work(RUN_ID)
    service.memory_runtime.clear()
    await service.request(RUN_ID, "running")
    task = service._tasks.get(RUN_ID)
    if task:
        await task
    assert (await service.report(RUN_ID)).execution.status == "completed"
    await service.close()


async def test_actual_persona_policy_and_prompt_drift_are_captured(env, monkeypatch):
    from app.agents.personas import RouterPolicy
    from app.agents.prompts import PromptRegistry
    from app.services.deliberation import DeliberationService
    from app.services.personas import ScopedPersonaMemory

    db, pipeline = env[:2]
    turns = DeliberationService(
        pipeline,
        lambda scope: ScopedPersonaMemory(db, pipeline, None, scope),
        policy=RouterPolicy(temperature_cap=0.1),
    )
    service = manager(env, turns)
    await service.register(config())
    saved = await service.provenance(RUN_ID)
    assert saved.config.runtime["persona_policy"]["temperature_cap"] == 0.1
    assert all(p["temperature"] <= 0.1 for p in saved.config.personas.values())
    assert all(p["weights"]["relevance"] == 0.65 for p in saved.config.personas.values())
    version = PromptRegistry.version
    monkeypatch.setattr(PromptRegistry, "version", lambda self, name: version(self, name) + "new")
    with pytest.raises(ProvenanceConflictError):
        await service.work(RUN_ID)
    assert not await pipeline.router.ledger.entries_for_run(RUN_ID)
    assert await service.provenance(RUN_ID) == saved
