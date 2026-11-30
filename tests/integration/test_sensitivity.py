"""Paired curves use committed outcomes and real, scoped memory ranking."""

from decimal import Decimal
from uuid import uuid4

import pytest
from app.core.errors import ConflictError, NotFoundError
from app.domain.sensitivity import SweepRefs, render_sweep
from app.services.sensitivity import SensitivityService
from scripts.experiment_cleanup import cleanup_groups
from scripts.sweep_controls import plans, service


@pytest.fixture
async def env(database):
    async with service(database) as (runs, saver):
        yield SensitivityService(runs), saver


@pytest.mark.parametrize("lever", (0, 1))
async def test_actual_price_and_memory_response_curves_and_read_only_reload(env, lever):
    sweeps, saver = env
    plan = plans()[lever]
    refs = await sweeps.prepare(plan)
    report = await sweeps.run(plan, refs=refs, scope="scripted_controls")
    expected = (110, 120, 100, 100) if lever == 0 else (120, 120, 120, 100)
    assert report.complete
    assert [p.summary["balance:seller:budget"].mean for p in report.points] == list(expected)
    baseline = report.points[1]
    assert baseline.paired_delta["balance:seller:budget"].mean == 0
    for point in report.points:
        summary = point.summary["balance:seller:budget"]
        assert summary.samples == summary.expected == 2 and summary.sample_stddev == 0
        assert (
            point.paired_delta["balance:seller:budget"].mean
            == summary.mean - baseline.summary["balance:seller:budget"].mean
        )
        for sample in point.samples:
            actual = await sweeps.runs.report(sample.run_id)
            for witness in sample.witnesses:
                receipt = actual.trace[witness.round_number - 1]
                resolution = next(
                    r for r in receipt.snapshot.result.resolutions if r.agent_id == witness.actor
                )
                assert witness.accepted == resolution.accepted
                assert witness.event_id == resolution.event.id
            if lever == 1:
                decisions = [w for w in sample.witnesses if w.evidence_ids]
                assert decisions
                if point.value == Decimal("1.2"):
                    assert all(w.action == "wait" and "AVOID:" in w.reason for w in decisions)
                else:
                    assert any(w.action == "buy" and "BUY:" in w.reason for w in decisions)

    async def count_entries():
        total = 0
        for point in report.points:
            for sample in point.samples:
                total += len(
                    await sweeps.runs.pipeline.router.ledger.entries_for_run(sample.run_id)
                )
        return total

    entries = await count_entries()
    sweeps.runs.memory_runtime = {"different_analysis_runtime": True}
    reloaded = await sweeps.run(plan, refs=refs, scope="scripted_controls", execute=False)
    assert reloaded == report
    assert await count_entries() == entries
    assert "not a calibrated significance test" in render_sweep(report)
    assert "2/2" in render_sweep(report)
    # Baseline is the second group; cleanup must remove its children first.
    unrelated = await sweeps.repeats.create(
        plan.run, options=plan.options, halting=plan.halting, repeats=2
    )
    await cleanup_groups(sweeps.runs, saver, refs.groups)
    assert (await sweeps.repeats.get(unrelated.id)).id == unrelated.id
    with pytest.raises(NotFoundError, match="not found"):
        await sweeps.repeats.get(refs.groups[1])


async def test_incomplete_runs_and_unknown_metrics_do_not_generate_zero_curves(env):
    sweeps, _ = env
    plan = plans()[0]
    refs = await sweeps.prepare(plan)
    report = await sweeps.run(plan, refs=refs, scope="scripted_controls", execute=False)
    assert not report.complete
    assert all(not s.values for p in report.points for s in p.samples)
    assert all(not p.qualified and not p.summary and not p.paired_delta for p in report.points)
    # Reusing the same groups with another analysis plan is an explicit mismatch.
    bad = plan.model_copy(update={"metrics": ("typo:unknown",)})
    with pytest.raises(ConflictError, match="another plan"):
        await sweeps.validate(bad, refs)
    unknown_refs = SweepRefs(plan_hash=plan.plan_hash, groups=(uuid4(), *refs.groups[1:]))
    with pytest.raises(NotFoundError, match="not found"):
        await sweeps.validate(plan, unknown_refs)


async def test_unknown_metric_is_unqualified_after_complete_execution(env):
    sweeps, _ = env
    plan = plans()[0].model_copy(update={"metrics": ("typo:unknown",)})
    report = await sweeps.run(plan, scope="scripted_controls")
    assert not report.complete
    assert all(not point.summary and not point.paired_delta for point in report.points)
    assert all("missing metrics" in "; ".join(point.issues) for point in report.points)
