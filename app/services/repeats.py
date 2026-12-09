"""Create paired conditions, then summarize authoritative committed round receipts."""

from typing import Literal
from uuid import UUID, uuid4

from app.core.errors import ConflictError, NotFoundError
from app.domain.experiments import (
    MetricRound,
    NoiseBand,
    RepeatGroup,
    RepeatMember,
    RepeatResults,
    RepeatStatus,
    aggregate,
    noise_bands,
    observations,
    paired_observations,
    repeat_seeds,
)
from app.domain.halting import ExecutionRecord, ExecutionReport, HaltingConfig
from app.domain.provenance import config_diff, validate_intervention
from app.domain.referee import RefereeConfig
from app.domain.run_control import RunOptions
from app.domain.scheduling import SchedulerConfig
from app.domain.semantic import SemanticBatch
from app.infra.models import RunMemorySeedRow
from app.infra.repositories.repeats import RepeatRepository
from app.infra.repositories.run_control import RunControlRepository
from app.infra.repositories.semantic import WorldSemanticRepository
from app.services.runs import RunService


class RepeatService:
    def __init__(self, runs: RunService) -> None:
        self.runs, self.db = runs, runs.db

    async def get(self, identifier: UUID) -> RepeatGroup:
        async with self.db.session() as session:
            group = await RepeatRepository(session).get(identifier)
        if group is None:
            raise NotFoundError("Repeat group not found.")
        return group

    async def create(
        self,
        run: RefereeConfig,
        *,
        options: RunOptions,
        halting: HaltingConfig,
        scheduler: SchedulerConfig | None = None,
        repeats: int = 3,
        paired_with: UUID | None = None,
        declared_paths: tuple[str, ...] = (),
        semantic_seed: tuple[SemanticBatch, ...] | None = None,
    ) -> RepeatGroup:
        seeds = repeat_seeds(run.seed, repeats)
        scheduler = scheduler or SchedulerConfig(seed=run.seed)
        if scheduler.seed != run.seed:
            raise ValueError("scheduler seed must match run seed")
        parent = await self.get(paired_with) if paired_with is not None else None
        if parent is None and declared_paths:
            raise ValueError("declared interventions require paired_with")
        if parent is not None and tuple(m.seed for m in parent.members) != seeds:
            raise ConflictError("Paired conditions require the same base seed and repeat count.")
        options = options.model_copy(update={"paired_randomness": True})
        frozen: tuple[SemanticBatch, ...]
        if parent is not None:
            frozen = parent.semantic_seed
        elif semantic_seed is not None:
            frozen = semantic_seed
        else:
            async with self.db.session() as session:
                # One MVCC snapshot for the whole roster, before any member can
                # publish new learning and contaminate a later repeat.
                await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                batches = []
                for actor in sorted(run.world.agent_ids):
                    batches.extend(
                        await WorldSemanticRepository(
                            session,
                            world_id=run.world.id,
                            agent_id=actor,
                        ).recent(excluding_run=UUID(int=0))
                    )
                frozen = tuple(batches)
        options = options.model_copy(
            update={"semantic_seed": frozen if options.carry_memory else None}
        )
        kind: Literal["repeats", "baseline", "intervention"] = "repeats"
        members: list[RepeatMember] = []
        async with self.db.session() as session:
            for index, seed in enumerate(seeds):
                member_run = run.model_copy(update={"run_id": uuid4(), "seed": seed})
                policy = scheduler.model_copy(update={"seed": seed})
                record = ExecutionRecord(
                    run_id=member_run.run_id,
                    halting=halting,
                    scheduler=policy,
                    carry_memory=options.carry_memory,
                )
                config = self.runs._capture(member_run, record, options)
                if parent is not None:
                    prior_config = await self.runs.provenance(parent.members[index].run_id)
                    if prior_config.config_hash != parent.members[index].config_hash:
                        raise ConflictError("Paired condition's configuration was changed.")
                    differences = config_diff(prior_config.config, config)
                    try:
                        validate_intervention(differences, declared_paths)
                    except ValueError as error:
                        raise ConflictError(str(error)) from error
                    kind = "intervention" if differences else "baseline"
                await self.runs.register(
                    member_run, options=options, halting=halting, scheduler=policy, session=session
                )
                members.append(
                    RepeatMember(
                        run_id=member_run.run_id, seed=seed, config_hash=config.config_hash
                    )
                )
            group = RepeatGroup(
                id=uuid4(),
                paired_with=paired_with,
                kind=kind,
                declared_paths=declared_paths,
                members=tuple(members),
                semantic_seed=frozen,
            )
            await RepeatRepository(session).add(group)
            await session.commit()
        return group

    async def pair(self, parent_id: UUID, *, questions: dict[str, str]) -> RepeatGroup:
        """Re-create a control group's configuration, changing only questions asked.

        The request is the declaration: each question that differs from the
        control's is declared at its JSON Pointer, and `create` still compares the
        full captured configuration, so nothing else can change unannounced. No
        questions makes an A-vs-A calibration group.
        """
        parent = await self.get(parent_id)
        if parent.paired_with is not None:
            raise ConflictError("Pair new conditions with the control group, not a paired one.")
        run, record, options = await self.runs.blueprint(parent.members[0].run_id)
        changed = sorted(a for a, text in questions.items() if options.questions.get(a) != text)
        return await self.create(
            run,
            options=options.model_copy(update={"questions": {**options.questions, **questions}}),
            halting=record.halting,
            scheduler=record.scheduler,
            repeats=len(parent.members),
            paired_with=parent.id,
            declared_paths=tuple(f"/options/questions/{_pointer(a)}" for a in changed),
        )

    def launch(self, group: RepeatGroup) -> None:
        for member in group.members:
            self.runs.launch(member.run_id)

    async def _reports(self, group: RepeatGroup) -> list[ExecutionReport]:
        reports = []
        for member in group.members:
            config = await self.runs.provenance(member.run_id)
            if config.config_hash != member.config_hash or config.config.seed != member.seed:
                raise ConflictError("Repeat membership does not match saved provenance.")
            reports.append(await self.runs.report(member.run_id))
        return reports

    async def _issues(self, group: RepeatGroup, reports: list[ExecutionReport]) -> list[str]:
        issues = []
        for member, report in zip(group.members, reports, strict=True):
            if report.execution.status != "completed":
                issues.append(f"{member.run_id}: {report.execution.status}")
            if any(r.snapshot.metrics.round_failed_turns for r in report.trace):
                issues.append(f"{member.run_id}: failed persona turns")
            if report.execution.carry_memory:
                async with self.db.session() as session:
                    row = await RunControlRepository(session, member.run_id).get()
                    seed = await session.get(RunMemorySeedRow, member.run_id)
                assert row is not None
                frozen = RunOptions.model_validate(row.options).semantic_seed
                expected = sorted(str(batch.id) for batch in frozen or ())
                if frozen is None or seed is None or sorted(seed.batch_ids) != expected:
                    issues.append(f"{member.run_id}: memory seed is not prepared as frozen")
        return issues

    async def results(self, identifier: UUID) -> RepeatResults:
        group = await self.get(identifier)
        reports = await self._reports(group)
        issues = await self._issues(group, reports)
        series = aggregate([observations(report) for report in reports])
        statuses = tuple(
            RepeatStatus(
                run_id=m.run_id,
                seed=m.seed,
                status=r.execution.status,
                reason=r.execution.reason,
                reached_round=r.final_state.round_number,
            )
            for m, r in zip(group.members, reports, strict=True)
        )
        complete = all(r.execution.status == "completed" for r in reports)
        deltas: tuple[MetricRound, ...] = ()
        ready = False
        bands: tuple[NoiseBand, ...] = ()
        if group.paired_with is not None:
            parent = await self.get(group.paired_with)
            before = await self._reports(parent)
            issues.extend(await self._issues(parent, before))
            for left, right in zip(parent.members, group.members, strict=True):
                a, b = (
                    await self.runs.provenance(left.run_id),
                    await self.runs.provenance(right.run_id),
                )
                try:
                    validate_intervention(config_diff(a.config, b.config), group.declared_paths)
                except ValueError as error:
                    raise ConflictError(str(error)) from error
            deltas = aggregate(
                paired_observations(
                    [observations(r) for r in before], [observations(r) for r in reports]
                )
            )
            horizons = {r.final_state.round_number for r in [*before, *reports]}
            if len(horizons) != 1:
                issues.append("Unequal round horizons; no complete paired band is available.")
            if len(reports) < 2:
                issues.append("At least two pairs are required to estimate spread.")
            ready = not issues and bool(deltas)
            if ready and group.kind == "baseline":
                bands = noise_bands(deltas)
        modes = set()
        for member in group.members:
            router = (await self.runs.provenance(member.run_id)).config.runtime.get("router")
            if isinstance(router, dict):
                modes.add(str(router.get("cache_mode", "unknown")))
        return RepeatResults(
            group=group,
            complete=complete,
            comparison_ready=ready,
            issues=tuple(issues),
            statuses=statuses,
            series=series,
            paired_deltas=deltas,
            noise_bands=bands,
            execution_modes=tuple(sorted(modes)),
        )


def _pointer(token: str) -> str:
    """RFC 6901 escaping for one JSON Pointer reference token."""
    return token.replace("~", "~0").replace("/", "~1")
