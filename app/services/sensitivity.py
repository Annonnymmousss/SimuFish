"""Persist a fixed-horizon sweep, validate the single lever, then read actual receipts."""

from collections.abc import Awaitable, Callable
from decimal import Decimal

from app.core.errors import ConflictError
from app.domain.experiments import observations, repeat_seeds, summarize
from app.domain.halting import ExecutionRecord
from app.domain.provenance import RunConfig, config_diff
from app.domain.scheduling import SchedulerConfig
from app.domain.semantic import SemanticBatch
from app.domain.sensitivity import (
    SweepPlan,
    SweepPoint,
    SweepRefs,
    SweepReport,
    SweepSample,
    SweepWitness,
)
from app.services.repeats import RepeatService
from app.services.runs import RunService


def lever_paths(plan: SweepPlan, before: RunConfig, after: RunConfig) -> tuple[str, ...]:
    changes = config_diff(before, after)
    entity = plan.entity.replace("~", "~0").replace("/", "~1")
    for change in changes:
        if plan.lever == "price":
            valid = change.path == f"/setup/prices/{entity}"
        else:
            valid = change.path in {
                f"/options/persona_controls/retrieval_factors/{plan.weight}",
                f"/runtime/persona_policy/controls/retrieval_factors/{plan.weight}",
            } or (
                change.path.startswith("/personas/")
                and change.path.endswith(f"/weights/{plan.weight}")
            )
        if not valid:
            raise ConflictError(f"Sweep changed another input: {change.path}")
    return tuple(c.path for c in changes)


class SensitivityService:
    def __init__(self, runs: RunService) -> None:
        self.runs, self.repeats = runs, RepeatService(runs)

    def capture(
        self, plan: SweepPlan, value: Decimal, *, frozen: tuple[SemanticBatch, ...] | None = None
    ) -> RunConfig:
        run, options = plan.condition(value)
        options = options.model_copy(
            update={
                "paired_randomness": True,
                "semantic_seed": frozen if options.carry_memory else None,
            }
        )
        return self.runs._capture(
            run,
            ExecutionRecord(
                run_id=run.run_id,
                scheduler=plan.scheduler or SchedulerConfig(seed=run.seed),
                halting=plan.halting,
                carry_memory=options.carry_memory,
            ),
            options,
        )

    async def prepare(self, plan: SweepPlan) -> SweepRefs:
        baseline = self.capture(plan, plan.baseline)
        for value in plan.values:
            lever_paths(plan, baseline, self.capture(plan, value))
        run, options = plan.condition(plan.baseline)
        root = await self.repeats.create(
            run,
            options=options,
            halting=plan.halting,
            scheduler=plan.scheduler,
            repeats=plan.repeats,
            semantic_seed=options.semantic_seed,
        )
        reference = (await self.runs.provenance(root.members[0].run_id)).config
        groups = []
        for value in plan.values:
            if value == plan.baseline:
                groups.append(root.id)
                continue
            run, options = plan.condition(value)
            paths = lever_paths(
                plan, reference, self.capture(plan, value, frozen=root.semantic_seed)
            )
            group = await self.repeats.create(
                run,
                options=options,
                halting=plan.halting,
                scheduler=plan.scheduler,
                repeats=plan.repeats,
                paired_with=root.id,
                declared_paths=paths,
            )
            groups.append(group.id)
        return SweepRefs(plan_hash=plan.plan_hash, groups=tuple(groups))

    async def validate(self, plan: SweepPlan, refs: SweepRefs) -> None:
        if refs.plan_hash != plan.plan_hash:
            raise ConflictError("Sweep manifest belongs to another plan.")
        root_id = refs.groups[plan.values.index(plan.baseline)]
        root = await self.repeats.get(root_id)
        if root.paired_with is not None:
            raise ConflictError("Sweep baseline must be an independent root group.")
        for value, identifier in zip(plan.values, refs.groups, strict=True):
            group = await self.repeats.get(identifier)
            if (
                tuple(m.seed for m in group.members) != repeat_seeds(plan.run.seed, plan.repeats)
                or group.semantic_seed != root.semantic_seed
                or (identifier != root_id and group.paired_with != root_id)
            ):
                raise ConflictError("Sweep membership, seeds or frozen knowledge do not match.")
            for index, member in enumerate(group.members):
                cfg = await self.runs.provenance(member.run_id)
                baseline = await self.runs.provenance(root.members[index].run_id)
                if cfg.config_hash != member.config_hash or cfg.config.seed != member.seed:
                    raise ConflictError("Sweep configuration no longer matches membership.")
                lever_paths(plan, baseline.config, cfg.config)
                expected = self.capture(plan, value, frozen=root.semantic_seed).model_copy(
                    update={"seed": member.seed}
                )
                # Historical analysis uses saved runtime identities; intended inputs
                # still have to match the supplied plan exactly.
                for field in ("world", "setup", "options", "halting"):
                    if getattr(cfg.config, field) != getattr(expected, field):
                        raise ConflictError(f"Recorded sweep {field} does not match the plan.")
                if cfg.config.memory.get("carry_memory") != plan.options.carry_memory:
                    raise ConflictError("Recorded carry setting does not match the sweep.")
                scheduler = plan.scheduler or SchedulerConfig(seed=member.seed)
                if cfg.config.scheduler != scheduler.model_copy(
                    update={"seed": member.seed}
                ).model_dump(mode="json"):
                    raise ConflictError("Recorded scheduler does not match the sweep.")

    async def report(self, plan: SweepPlan, refs: SweepRefs, *, scope: str) -> SweepReport:
        await self.validate(plan, refs)
        points: list[SweepPoint] = []
        modes: set[str] = set()
        for value, identifier in zip(plan.values, refs.groups, strict=True):
            result = await self.repeats.results(identifier)
            reports = await self.repeats._reports(result.group)
            issues = list(result.issues)
            samples = []
            modes.update(result.execution_modes)
            for member, report in zip(result.group.members, reports, strict=True):
                vector = observations(report).get(plan.halting.max_rounds, {})
                structural = {
                    f"holding:{actor}:{entity}"
                    for actor in plan.run.world.agent_ids
                    for entity in plan.run.world.entity_names
                }
                if not vector:
                    structural = set()  # A missing round never supplies structural zeros.
                missing = set(plan.metrics) - vector.keys() - structural
                if missing:
                    issues.append(f"{member.run_id}: missing metrics {sorted(missing)}")
                if report.final_state.round_number != plan.halting.max_rounds:
                    issues.append(f"{member.run_id}: expected fixed round horizon")
                witnesses = []
                for receipt in report.trace:
                    for resolution in receipt.snapshot.result.resolutions:
                        turn = next(
                            t for t in receipt.snapshot.turns if t.agent_id == resolution.agent_id
                        )
                        if turn.evidence_ids or resolution.action.action != "wait":
                            witnesses.append(
                                SweepWitness(
                                    round_number=receipt.snapshot.result.round_number,
                                    actor=resolution.agent_id,
                                    action=resolution.action.action,
                                    accepted=resolution.accepted,
                                    event_id=resolution.event.id if resolution.event else None,
                                    evidence_ids=turn.evidence_ids,
                                    reason=resolution.action.reason,
                                )
                            )
                samples.append(
                    SweepSample(
                        run_id=member.run_id,
                        seed=member.seed,
                        config_hash=member.config_hash,
                        status=report.execution.status,
                        reached_round=report.final_state.round_number,
                        values={
                            k: vector.get(k, Decimal(0))
                            for k in plan.metrics
                            if k in vector or k in structural
                        },
                        witnesses=tuple(witnesses),
                    )
                )
            qualified = not issues and result.complete
            summary = (
                {
                    metric: summarize([s.values[metric] for s in samples], plan.repeats)
                    for metric in plan.metrics
                }
                if qualified
                else {}
            )
            points.append(
                SweepPoint(
                    value=value,
                    group_id=identifier,
                    qualified=qualified,
                    issues=tuple(issues),
                    samples=tuple(samples),
                    summary=summary,
                )
            )
        baseline = points[plan.values.index(plan.baseline)]
        for index, point in enumerate(points):
            if baseline.qualified and point.qualified:
                deltas = {
                    metric: summarize(
                        [
                            b.values[metric] - a.values[metric]
                            for a, b in zip(baseline.samples, point.samples, strict=True)
                        ],
                        plan.repeats,
                    )
                    for metric in plan.metrics
                }
                points[index] = point.model_copy(update={"paired_delta": deltas})
        root = await self.repeats.get(baseline.group_id)
        reference = (await self.runs.provenance(root.members[0].run_id)).config
        return SweepReport(
            scope=scope,
            plan=plan,
            refs=refs,
            reference_config=reference,
            complete=all(p.qualified for p in points),
            points=tuple(points),
            execution_modes=tuple(sorted(modes)),
        )

    async def run(
        self,
        plan: SweepPlan,
        *,
        scope: str,
        refs: SweepRefs | None = None,
        execute: bool = True,
        save: Callable[[SweepRefs], Awaitable[None]] | None = None,
    ) -> SweepReport:
        plan = SweepPlan.model_validate_json(plan.model_dump_json())
        if refs is None:
            if not execute:
                raise ConflictError("Recorded analysis requires a sweep manifest.")
            refs = await self.prepare(plan)
            if save is not None:
                await save(refs)
        await self.validate(plan, refs)
        if execute:
            # Baseline need not be the lowest lever value.
            for identifier in refs.groups:
                for member in (await self.repeats.get(identifier)).members:
                    await self.runs.work(member.run_id)
        return await self.report(plan, refs, scope=scope)
