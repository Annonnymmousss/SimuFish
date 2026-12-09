"""Calibrate, hold out A-vs-A and detect a real referee-resolved price intervention."""

from uuid import UUID, uuid4

import httpx
import pytest
from app.agents.graph.checkpointer import checkpointer
from app.api.exception_handlers import register_exception_handlers
from app.api.v1.runs import router
from app.core.errors import ConflictError
from app.domain.actions import EntityTarget, PriceChange
from app.domain.deliberation import DeliberationBatch
from app.domain.halting import HaltingConfig
from app.domain.referee import RoundRequest, Submission
from app.domain.run_control import RunOptions
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.services.divergence import DivergenceService
from app.services.repeats import RepeatService
from fastapi import FastAPI

from tests.integration.test_broadcast import pipeline_for
from tests.integration.test_execution import Turns
from tests.integration.test_run_controls import manager
from tests.unit.test_referee import config


class PriceTurns(Turns):
    async def deliberate(self, run, state, schedule, **kwargs):
        batch = await super().deliberate(run, state, schedule, **kwargs)
        turns = tuple(
            turn.model_copy(
                update={
                    "proposal": PriceChange(
                        reason="Reviewed price intervention",
                        target=EntityTarget(id="Product"),
                        new_price="20",
                    )
                }
            )
            if turn.agent_id == "seller"
            and state.round_number >= 1
            and kwargs.get("questions", {}).get("seller") == "Raise the product price"
            else turn
            for turn in batch.turns
        )
        return DeliberationBatch(
            request=RoundRequest(
                run_id=run.run_id,
                round_number=schedule.round_number,
                actions=tuple(Submission(agent_id=t.agent_id, action=t.proposal) for t in turns),
            ),
            turns=turns,
        )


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


async def condition(repeats, *, parent=None, treatment=False, rounds=3):
    return await repeats.create(
        config(),
        options=RunOptions(questions={"seller": "Raise the product price"} if treatment else {}),
        halting=HaltingConfig(max_rounds=rounds, convergence=False),
        paired_with=parent,
        declared_paths=("/options/questions/seller",) if treatment else (),
    )


async def run_all(service, *groups):
    for group in groups:
        for member in group.members:
            await service.work(member.run_id)


async def test_held_out_aa_does_not_fire_against_separate_calibration(env):
    service = manager(env, PriceTurns())
    repeats = RepeatService(service)
    a = await condition(repeats)
    calibration = await condition(repeats, parent=a.id)
    held_out = await condition(repeats, parent=a.id)
    await run_all(service, a, calibration, held_out)
    assert calibration.id != held_out.id
    assert {m.run_id for m in calibration.members}.isdisjoint(m.run_id for m in held_out.members)
    report = await DivergenceService(service).report(held_out.id, calibration.id)
    assert report.interpretation == "within_observed_noise"
    assert report.detection.first_round is None
    assert not report.evidence
    assert all(point.distance == 0 and not point.breaches for point in report.detection.rounds)
    with pytest.raises(ConflictError, match="separate"):
        await DivergenceService(service).report(calibration.id, calibration.id)


async def test_price_divergence_has_earliest_round_grounded_both_sides_and_api(env):
    service = manager(env, PriceTurns())
    repeats = RepeatService(service)
    a = await condition(repeats)
    calibration = await condition(repeats, parent=a.id)
    b = await condition(repeats, parent=a.id, treatment=True)
    await run_all(service, a, calibration, b)
    detector = DivergenceService(service)
    report = await detector.report(b.id, calibration.id)
    assert report.interpretation == "intervention_divergence"
    assert (report.detection.first_round, report.detection.confirmed_round) == (2, 3)
    assert "price:Product" in report.detection.sustained_metrics
    assert len(report.evidence) == 12  # 3 seeds x 2 conditions x 2 evidence rounds
    assert {e.condition for e in report.evidence} == {"control", "treatment"}
    assert {e.round_number for e in report.evidence} == {2, 3}
    assert len(report.config_hashes["control"]) == len(report.config_hashes["calibration"]) == 3
    for evidence in report.evidence:
        source = await service.report(evidence.run_id)
        actual = next(
            r.snapshot.result
            for r in source.trace
            if r.snapshot.result.round_number == evidence.round_number
        )
        assert evidence.events == actual.events and evidence.actions == actual.resolutions
        assert all(event.round == evidence.round_number for event in evidence.events)
        if evidence.condition == "treatment" and evidence.round_number == 2:
            assert any(
                action.accepted and action.action.action == "price_change"
                for action in evidence.actions
            )
    reloaded = DivergenceService(manager(env, PriceTurns()))
    assert await reloaded.report(b.id, calibration.id) == report
    app = FastAPI()
    app.state.runs = service
    register_exception_handlers(app)
    app.include_router(router, prefix="/api/v1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        path = f"/api/v1/runs/repeats/{b.id}/divergence"
        response = await client.get(path, params={"baseline_group_id": str(calibration.id)})
        assert response.status_code == 200
        assert response.json() == report.model_dump(mode="json")
        assert (await client.get(path)).status_code == 422
        assert (
            await client.get(path, params={"baseline_group_id": str(uuid4())})
        ).status_code == 404
    assert "not proof of causation" in report.caveat


async def test_incomplete_target_and_unrelated_calibration_are_rejected(env):
    service = manager(env, PriceTurns())
    repeats = RepeatService(service)
    a = await condition(repeats)
    calibration = await condition(repeats, parent=a.id)
    b = await condition(repeats, parent=a.id, treatment=True)
    await run_all(service, a, calibration)
    with pytest.raises(ConflictError, match="complete"):
        await DivergenceService(service).report(b.id, calibration.id)
    unrelated_a = await condition(repeats)
    unrelated_calibration = await condition(repeats, parent=unrelated_a.id)
    with pytest.raises(ConflictError, match="same control"):
        await DivergenceService(service).report(b.id, unrelated_calibration.id)
    with pytest.raises(ConflictError, match="A-vs-A"):
        await DivergenceService(service).report(b.id, a.id)


async def test_pair_route_clones_the_control_and_declares_only_its_questions(env, monkeypatch):
    service = manager(env, PriceTurns())
    a = await condition(RepeatService(service))
    launched = []
    monkeypatch.setattr(RepeatService, "launch", lambda self, group: launched.append(group.id))
    app = FastAPI()
    app.state.runs = service
    register_exception_handlers(app)
    app.include_router(router, prefix="/api/v1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        path = f"/api/v1/runs/repeats/{a.id}/pair"
        calibration = (await client.post(path, json={})).json()
        treatment = (
            await client.post(path, json={"questions": {"seller": "Raise the product price"}})
        ).json()
        assert (calibration["kind"], calibration["declared_paths"]) == ("baseline", [])
        assert treatment["kind"] == "intervention"
        assert treatment["declared_paths"] == ["/options/questions/seller"]
        assert launched == [UUID(calibration["group_id"]), UUID(treatment["group_id"])]
        unknown = await client.post(path, json={"questions": {"ghost": "Hello"}})
        assert unknown.status_code == 422
        nested = f"/api/v1/runs/repeats/{treatment['group_id']}/pair"
        assert (await client.post(nested, json={})).status_code == 409
        assert (await client.post(path, json={"questions": {"seller": ""}})).status_code == 422
    repeats = RepeatService(service)
    calibration_group = await repeats.get(UUID(calibration["group_id"]))
    treatment_group = await repeats.get(UUID(treatment["group_id"]))
    await run_all(service, a, calibration_group, treatment_group)
    report = await DivergenceService(service).report(treatment_group.id, calibration_group.id)
    assert report.interpretation == "intervention_divergence"
    assert "price:Product" in report.detection.sustained_metrics
