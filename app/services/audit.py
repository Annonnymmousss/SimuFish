"""One-factor cohorts with frozen knowledge, independent calibration and per-seed claims."""

from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal

from app.core.errors import ConflictError
from app.domain.audit import AuditVariant, audit_matrix
from app.domain.experiments import observations, repeat_seeds
from app.domain.halting import ExecutionRecord
from app.domain.provenance import config_diff, validate_intervention
from app.domain.robustness import (
    AuditCase,
    AuditObservation,
    AuditPlan,
    AuditRefs,
    RobustnessReport,
    classify,
)
from app.domain.scheduling import SchedulerConfig
from app.services.divergence import DivergenceService
from app.services.repeats import RepeatService
from app.services.runs import RunService


class AuditService:
    def __init__(self, runs: RunService) -> None:
        self.runs, self.repeats = runs, RepeatService(runs)

    async def prepare(
        self, plan: AuditPlan, variant: AuditVariant, *, anchor: AuditRefs | None = None
    ) -> AuditRefs:
        seed = (
            (await self.repeats.get(anchor.control)).semantic_seed if anchor is not None else None
        )
        control_options = plan.control.model_copy(update={"persona_controls": variant.controls})
        treatment_options = plan.treatment.model_copy(update={"persona_controls": variant.controls})
        scheduler = SchedulerConfig(seed=plan.run.seed, policy=variant.scheduler)
        record = ExecutionRecord(
            run_id=plan.run.run_id,
            halting=plan.halting,
            scheduler=scheduler,
            carry_memory=control_options.carry_memory,
        )
        before = self.runs._capture(plan.run, record, control_options)
        after = self.runs._capture(
            plan.run,
            record.model_copy(update={"carry_memory": treatment_options.carry_memory}),
            treatment_options,
        )
        # Validate the intervention before allocating any durable groups or
        # spending tokens. The repeat layer rechecks after freezing knowledge.
        validate_intervention(config_diff(before, after), plan.declared_paths)
        a = await self.repeats.create(
            plan.run,
            options=control_options,
            halting=plan.halting,
            repeats=plan.repeats,
            scheduler=scheduler,
            semantic_seed=seed,
        )
        cal = await self.repeats.create(
            plan.run,
            options=control_options,
            halting=plan.halting,
            repeats=plan.repeats,
            scheduler=scheduler,
            paired_with=a.id,
        )
        held = await self.repeats.create(
            plan.run,
            options=control_options,
            halting=plan.halting,
            repeats=plan.repeats,
            scheduler=scheduler,
            paired_with=a.id,
        )
        b = await self.repeats.create(
            plan.run,
            options=treatment_options,
            halting=plan.halting,
            repeats=plan.repeats,
            scheduler=scheduler,
            paired_with=a.id,
            declared_paths=plan.declared_paths,
        )
        return AuditRefs(
            variant=variant, control=a.id, calibration=cal.id, holdout=held.id, treatment=b.id
        )

    async def validate(self, plan: AuditPlan, refs: AuditRefs) -> None:
        matrix = {v.name: v for v in audit_matrix()}
        if matrix.get(refs.variant.name) != refs.variant:
            raise ConflictError("Audit setting does not match the required one-factor matrix.")
        root = await self.repeats.get(refs.control)
        for role, identifier in (
            ("control", refs.control),
            ("calibration", refs.calibration),
            ("holdout", refs.holdout),
            ("treatment", refs.treatment),
        ):
            group = await self.repeats.get(identifier)
            if tuple(m.seed for m in group.members) != repeat_seeds(plan.run.seed, plan.repeats):
                raise ConflictError("Audit repeat seeds do not match the plan.")
            if role != "control" and group.paired_with != refs.control:
                raise ConflictError("Audit conditions do not share their declared control.")
            expected = plan.treatment if role == "treatment" else plan.control
            expected = expected.model_copy(
                update={
                    "paired_randomness": True,
                    "persona_controls": refs.variant.controls,
                    "semantic_seed": root.semantic_seed if expected.carry_memory else None,
                }
            )
            for member in group.members:
                cfg = (await self.runs.provenance(member.run_id)).config
                if (
                    cfg.world != plan.run.world.model_dump(mode="json")
                    or cfg.setup
                    != plan.run.model_dump(mode="json", exclude={"run_id", "seed", "world"})
                    or cfg.options != expected.model_dump(mode="json", exclude={"carry_memory"})
                    or cfg.memory.get("carry_memory") != expected.carry_memory
                    or cfg.scheduler
                    != SchedulerConfig(seed=member.seed, policy=refs.variant.scheduler).model_dump(
                        mode="json"
                    )
                    or cfg.halting != plan.halting.model_dump(mode="json")
                ):
                    raise ConflictError("Recorded audit inputs do not match the plan and setting.")

    async def evaluate(self, plan: AuditPlan, refs: AuditRefs, anchor: AuditRefs) -> AuditCase:
        await self.validate(plan, refs)
        base, current = await self.repeats.get(anchor.control), await self.repeats.get(refs.control)
        for base_member, current_member in zip(base.members, current.members, strict=True):
            left = await self.runs.provenance(base_member.run_id)
            right = await self.runs.provenance(current_member.run_id)
            prefixes = (
                "/scheduler/policy",
                "/options/persona_controls/",
                "/runtime/persona_policy/controls/",
            )
            for change in config_diff(left.config, right.config):
                derived = change.path.startswith("/personas/") and any(
                    marker in change.path
                    for marker in ("/weights/", "/output_tokens", "/content_chars")
                )
                if not derived and not change.path.startswith(prefixes):
                    raise ConflictError(
                        f"Audit changed an undeclared nuisance input: {change.path}"
                    )
        aa = await DivergenceService(self.runs).report(refs.holdout, refs.calibration)
        ab = await DivergenceService(self.runs).report(refs.treatment, refs.calibration)
        if aa.detection.first_round is not None:
            return AuditCase(
                refs=refs, qualified=False, issues=("Held-out A-vs-A baseline is unstable.",)
            )
        a, b = await self.repeats.get(refs.control), await self.repeats.get(refs.treatment)
        before, after = await self.repeats._reports(a), await self.repeats._reports(b)
        values = []
        for member, control, treatment in zip(b.members, before, after, strict=True):
            for claim in plan.claims:
                event_id = None
                if claim.kind == "terminal_delta_positive":
                    control_metrics = observations(control)[control.final_state.round_number]
                    treatment_metrics = observations(treatment)[treatment.final_state.round_number]
                    if (
                        claim.metric not in control_metrics
                        and claim.metric not in treatment_metrics
                    ):
                        raise ConflictError(f"Audit metric is unobserved: {claim.metric}")
                    av = control_metrics.get(claim.metric, Decimal(0))
                    bv = treatment_metrics.get(claim.metric, Decimal(0))
                    observed: str | int | None = str(bv - av)
                    supports = bv > av
                else:
                    action = next(
                        (
                            r
                            for receipt in treatment.trace
                            for r in receipt.snapshot.result.resolutions
                            if r.accepted and r.action.action == claim.action
                        ),
                        None,
                    )
                    observed = action.event.round if action is not None else None
                    event_id = action.event.id if action is not None else None
                    supports = observed == claim.expected_round
                values.append(
                    AuditObservation(
                        claim=claim.name,
                        seed=member.seed,
                        run_id=member.run_id,
                        observed=observed,
                        supports=supports,
                        event_id=event_id,
                    )
                )
        return AuditCase(
            refs=refs,
            qualified=True,
            divergence_round=ab.detection.first_round,
            observations=tuple(values),
            config_hashes=tuple(m.config_hash for m in b.members),
            condition_hashes={
                role: tuple(m.config_hash for m in (await self.repeats.get(identifier)).members)
                for role, identifier in (
                    ("control", refs.control),
                    ("calibration", refs.calibration),
                    ("holdout", refs.holdout),
                    ("treatment", refs.treatment),
                )
            },
            execution_modes=ab.execution_modes,
        )

    async def run(
        self,
        plan: AuditPlan,
        *,
        scope: str,
        refs: Sequence[AuditRefs] = (),
        execute: bool = True,
        variants: Sequence[AuditVariant] | None = None,
        save: Callable[[tuple[AuditRefs, ...]], Awaitable[None]] | None = None,
    ) -> RobustnessReport:
        plan = AuditPlan.model_validate_json(plan.model_dump_json())
        known = {r.variant.name: r for r in refs}
        selected = tuple(variants) if variants is not None else audit_matrix()
        anchor = known.get("baseline")
        cases = []
        for variant in selected:
            ref = known.get(variant.name)
            if ref is None:
                if not execute:
                    continue
                ref = await self.prepare(plan, variant, anchor=anchor)
                known[variant.name] = ref
                if save is not None:
                    await save(tuple(known.values()))
            if anchor is None:
                if variant.name != "baseline":
                    raise ConflictError("An audit requires its baseline setting first.")
                anchor = ref
            await self.validate(plan, ref)
            if execute:
                for identifier in (ref.control, ref.calibration, ref.holdout, ref.treatment):
                    for member in (await self.repeats.get(identifier)).members:
                        await self.runs.work(member.run_id)
            try:
                cases.append(await self.evaluate(plan, ref, anchor))
            except ConflictError as error:
                cases.append(AuditCase(refs=ref, qualified=False, issues=(error.message,)))
        report = classify(plan, tuple(cases), scope=scope)
        if anchor is not None:
            root = await self.repeats.get(anchor.control)
            reference = (await self.runs.provenance(root.members[0].run_id)).config
            report = report.model_copy(update={"reference_config": reference})
        return report
