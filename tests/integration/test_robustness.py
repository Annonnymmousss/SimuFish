"""The audit reads actual referee receipts, survives reload and fails closed on drift."""

import pytest
from app.agents.graph.checkpointer import checkpointer
from app.core.errors import ConflictError
from app.domain.audit import audit_matrix
from app.domain.robustness import AuditRefs
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.services.audit import AuditService
from scripts.audit import scripted_plan

from tests.integration.test_broadcast import pipeline_for
from tests.integration.test_divergence import PriceTurns
from tests.integration.test_run_controls import manager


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


async def test_calibrated_audit_records_counterexample_and_reloads_without_calls(env):
    service = AuditService(manager(env, PriceTurns()))
    plan = scripted_plan()
    variants = (audit_matrix()[0], audit_matrix()[2])
    saved: list[AuditRefs] = []

    async def save(refs):
        saved[:] = refs

    report = await service.run(plan, scope="scripted_controls", variants=variants, save=save)
    assert all(c.qualified for c in report.cases)
    assert not report.complete  # Partial matrix must never support a robust conclusion.
    assert report.findings[0].label == "inconclusive"
    assert report.findings[1].label == "artifact"
    assert any(o.observed != 2 for o in report.findings[1].counterexamples)
    for observation in report.findings[1].counterexamples:
        source = await service.runs.report(observation.run_id)
        witness = next(
            resolution.event
            for receipt in source.trace
            for resolution in receipt.snapshot.result.resolutions
            if resolution.accepted and resolution.action.action == "price_change"
        )
        assert (witness.id, witness.round) == (observation.event_id, observation.observed)
    calls = sum(m.calls for m in env[2].values())
    reloaded = await AuditService(manager(env, PriceTurns())).run(
        plan, scope="scripted_controls", refs=saved, execute=False, variants=variants
    )
    assert reloaded == report
    assert sum(m.calls for m in env[2].values()) == calls
    different = plan.model_copy(
        update={"treatment": plan.treatment.model_copy(update={"questions": {}})}
    )
    with pytest.raises(ConflictError, match="inputs"):
        await service.validate(different, saved[0])


async def test_incomplete_cohorts_are_inconclusive_and_wrong_settings_rejected(env):
    service = AuditService(manager(env, PriceTurns()))
    plan = scripted_plan()
    refs = await service.prepare(plan, audit_matrix()[0])
    report = await service.run(plan, scope="scripted_controls", refs=(refs,), execute=False)
    assert len(report.cases) == 1 and not report.cases[0].qualified
    assert "complete" in report.cases[0].issues[0]
    assert all(f.label == "inconclusive" for f in report.findings)
    bad = refs.model_copy(
        update={"variant": refs.variant.model_copy(update={"scheduler": "random"})}
    )
    with pytest.raises(ConflictError, match="matrix"):
        await service.validate(plan, bad)


async def test_prepare_rejects_bad_declaration_before_allocating_groups(env):
    from app.infra.models import RepeatGroupRow
    from sqlalchemy import func, select

    service = AuditService(manager(env, PriceTurns()))
    bad = scripted_plan().model_copy(update={"declared_paths": ("/options/questions",)})
    with pytest.raises(ValueError, match="exactly"):
        await service.prepare(bad, audit_matrix()[0])
    async with env[0].session() as session:
        assert await session.scalar(select(func.count()).select_from(RepeatGroupRow)) == 0


async def test_later_cohorts_reuse_anchor_knowledge_even_after_new_learning(env):
    from uuid import uuid4

    from app.domain.semantic import SemanticBatch, SemanticFact
    from app.infra.repositories.semantic import WorldSemanticRepository

    from tests.integration.test_run_controls import add_world

    service = AuditService(manager(env, PriceTurns()))
    world = await add_world(env[0])
    plan = scripted_plan()
    anchor = await service.prepare(plan, audit_matrix()[0])
    assert (await service.repeats.get(anchor.control)).semantic_seed == ()
    batch = SemanticBatch(
        id=uuid4(),
        world_id=world.id,
        source_run_id=uuid4(),
        agent_id="seller",
        final_round=1,
        facts=(
            SemanticFact(
                text="A later run added new knowledge.",
                importance=5,
                source_memory_ids=(uuid4(),),
                source_event_ids=("later",),
            ),
        ),
    )
    async with env[0].session() as session:
        await WorldSemanticRepository(session, world_id=world.id, agent_id="seller").add(batch)
        await session.commit()
    next_case = await service.prepare(plan, audit_matrix()[1], anchor=anchor)
    for identifier in (
        next_case.control,
        next_case.calibration,
        next_case.holdout,
        next_case.treatment,
    ):
        assert (await service.repeats.get(identifier)).semantic_seed == ()
