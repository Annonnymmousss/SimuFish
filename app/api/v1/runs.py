"""Run cost rollups and durable inspector event streaming."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.responses import JSONResponse, Response, StreamingResponse

from app.agents.reporting import render_report
from app.api.deps import DatabaseDep, EmbedderDep, LLMDep, RunServiceDep, RunStreamDep
from app.core.errors import DomainValidationError, NotFoundError
from app.domain.analyst import AnalystBudget
from app.domain.audit import PersonaControls
from app.domain.cost import CostRollup
from app.domain.divergence import DivergenceReport
from app.domain.events import Event
from app.domain.experiments import RepeatResults
from app.domain.halting import HaltingConfig
from app.domain.interrogation import AgentQuestion, InterrogationReply
from app.domain.memory import Memory
from app.domain.provenance import ConfigComparison, RunProvenance
from app.domain.referee import RefereeConfig
from app.domain.reports import RenderedReport
from app.domain.run_control import ManagedRunReport, RunLaunch, RunOptions, RunSetup
from app.domain.scheduling import SchedulerConfig
from app.domain.stream import StreamRecord
from app.domain.world import ActionName
from app.infra.repositories.worlds import WorldRepository
from app.services.analyst import AnalystService
from app.services.bundles import BundleService
from app.services.divergence import DivergenceService
from app.services.interrogation import InterrogationService
from app.services.repeats import RepeatService
from app.services.report_verification import ReportVerificationService

router = APIRouter(prefix="/runs", tags=["runs"])


class EventStreamResponse(StreamingResponse):
    """Declares the SSE media type, so OpenAPI files the frame schema under it."""

    media_type = "text/event-stream"


@router.post("/{run_id}/agents/{agent_id}/chat", response_model=InterrogationReply)
async def interrogate_agent(
    run_id: UUID,
    agent_id: str,
    body: AgentQuestion,
    runs: RunServiceDep,
    embedder: EmbedderDep,
) -> InterrogationReply:
    return await InterrogationService(runs, embedder).ask(run_id, agent_id, body)


@router.get("/{run_id}/agents/{agent_id}/memories/{memory_id}", response_model=Memory)
async def interrogation_memory(
    run_id: UUID,
    agent_id: str,
    memory_id: UUID,
    runs: RunServiceDep,
    as_of_round: int = Query(ge=0),
) -> Memory:
    return await InterrogationService(runs).memory(run_id, agent_id, memory_id, as_of_round)


class GenerateReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    as_of_round: int | None = Field(default=None, ge=0)
    budget: AnalystBudget = Field(default_factory=AnalystBudget)
    comparison_group_id: UUID | None = None
    calibration_group_id: UUID | None = None
    draft_only: bool = False

    @model_validator(mode="after")
    def paired_comparison(self) -> GenerateReport:
        if (self.comparison_group_id is None) != (self.calibration_group_id is None):
            raise ValueError("comparison and calibration group IDs are required together")
        return self


@router.post("/{run_id}/report", response_model=RenderedReport)
async def generate_report(
    run_id: UUID, body: GenerateReport, runs: RunServiceDep
) -> RenderedReport:
    comparison = (
        (body.comparison_group_id, body.calibration_group_id)
        if body.comparison_group_id is not None and body.calibration_group_id is not None
        else None
    )
    try:
        report = await AnalystService(runs).report(
            run_id, as_of_round=body.as_of_round, budget=body.budget, comparison=comparison
        )
        if not body.draft_only:
            report = await ReportVerificationService(runs).verify(report, comparison=comparison)
    except ValueError as error:
        raise DomainValidationError(str(error)) from error
    return RenderedReport(report=report, markdown=render_report(report))


@router.get("/{run_id}/reports/{report_id}", response_model=RenderedReport)
async def get_report(run_id: UUID, report_id: UUID, runs: RunServiceDep) -> RenderedReport:
    report = await ReportVerificationService(runs).get(run_id, report_id)
    return RenderedReport(report=report, markdown=render_report(report))


@router.get("/{run_id}/event", response_model=Event)
async def get_event(
    run_id: UUID, runs: RunServiceDep, event_id: str = Query(min_length=1, max_length=64)
) -> Event:
    report = await runs.report(run_id)
    for receipt in report.trace:
        for event in receipt.snapshot.result.events:
            if event.id == event_id:
                return event
    raise NotFoundError("Event not found in this run.")


class BudgetStatus(BaseModel):
    ceiling: int
    spent: int
    remaining: int
    exhausted: bool


class CostResponse(BaseModel):
    run_id: UUID
    calls: int
    cache_hits: int
    cache_hit_rate: float
    failures: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    #: Tokens that actually reached a provider; replays are free.
    billable_tokens: int
    #: What this run would have cost on a paid tier — we run on free tiers.
    notional_cost_usd: float
    tokens_by_model: dict[str, int]
    tokens_by_task: dict[str, int]
    #: Which prompt versions this run spent its tokens on.
    tokens_by_prompt_version: dict[str, int]
    #: Tokens from calls with no prompt template; with the breakdown above, this
    #: accounts for every token in the run.
    unattributed_tokens: int
    #: Structured-output health: how many structured calls, and how often the
    #: model got the shape right without being asked to repair it.
    structured_calls: int
    structured_first_pass_rate: float
    budget: BudgetStatus

    @classmethod
    def of(cls, run_id: UUID, rollup: CostRollup, *, ceiling: int) -> CostResponse:
        return cls(
            run_id=run_id,
            calls=rollup.calls,
            cache_hits=rollup.cache_hits,
            cache_hit_rate=rollup.cache_hit_rate,
            failures=rollup.failures,
            input_tokens=rollup.input_tokens,
            output_tokens=rollup.output_tokens,
            total_tokens=rollup.total_tokens,
            billable_tokens=rollup.billable_tokens,
            notional_cost_usd=rollup.cost_usd,
            tokens_by_model=rollup.by_model,
            tokens_by_task=rollup.by_task,
            tokens_by_prompt_version=rollup.by_prompt_version,
            unattributed_tokens=rollup.unattributed_tokens,
            structured_calls=rollup.structured_calls,
            structured_first_pass_rate=rollup.structured_first_pass_rate,
            budget=BudgetStatus(
                ceiling=ceiling,
                spent=rollup.billable_tokens,
                remaining=max(0, ceiling - rollup.billable_tokens),
                exhausted=rollup.billable_tokens >= ceiling,
            ),
        )


@router.get("/{run_id}/cost", response_model=CostResponse)
async def get_run_cost(run_id: UUID, llm: LLMDep) -> CostResponse:
    """Token and cost rollup for a run, from the ledger.

    An unknown run is not an error: it reports zeros, because a run that has made
    no model calls yet is a legitimate state (and runs themselves arrive in Phase 10).
    """
    rollup = CostRollup.of(await llm.router.ledger.entries_for_run(run_id))
    return CostResponse.of(run_id, rollup, ceiling=llm.router.budget.ceiling)


@router.get(
    "/{run_id}/stream",
    response_class=EventStreamResponse,
    responses={
        200: {
            # Each SSE frame's `data:` line is one StreamRecord; publishing the
            # model lets the frontend's stream types be generated, not hand-written.
            "model": StreamRecord,
            "description": "Server-sent events. `id` is `<run_id>:<sequence>`, `event` is the "
            "record's kind and `data` is the JSON StreamRecord.",
        },
        204: {"description": "Reconnected at the terminal `run_done` event; nothing follows."},
    },
)
async def stream_run(run_id: UUID, request: Request, stream: RunStreamDep) -> Response:
    """Inspector timeline with durable, run-scoped Last-Event-ID replay."""
    cursor = await stream.validate(run_id, request.headers.get("last-event-id"))
    if cursor and await stream.terminal_at(run_id, cursor):
        return Response(status_code=204)
    return EventStreamResponse(
        stream.frames(run_id, cursor=cursor),
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class CreateRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    world_id: UUID
    seed: int = Field(default=7, ge=0)
    repeats: int = Field(default=3, ge=1, le=10, strict=True)
    paired_with: UUID | None = None
    declared_paths: tuple[str, ...] = ()
    rounds: int = Field(default=15, ge=1, le=10000)
    persona_controls: PersonaControls = Field(default_factory=PersonaControls)
    carry_memory: bool = False
    convergence: bool = True
    scheduler: SchedulerConfig | None = None
    setup: RunSetup = Field(default_factory=RunSetup)
    action_risks: dict[str, dict[ActionName, float]] = Field(default_factory=dict)
    questions: dict[str, str] = Field(default_factory=dict)


@router.post("", response_model=RunLaunch, status_code=201)
async def create_run(body: CreateRun, db: DatabaseDep, runs: RunServiceDep) -> RunLaunch:
    async with db.session() as session:
        world = await WorldRepository(session).get(body.world_id)
    if world is None:
        raise NotFoundError("Approved world not found.")
    try:
        run = RefereeConfig(run_id=uuid4(), seed=body.seed, world=world, **body.setup.model_dump())
        repeats = RepeatService(runs)
        group = await repeats.create(
            run,
            options=RunOptions(
                carry_memory=body.carry_memory,
                persona_controls=body.persona_controls,
                action_risks=body.action_risks,
                questions=body.questions,
            ),
            halting=HaltingConfig(max_rounds=body.rounds, convergence=body.convergence),
            scheduler=body.scheduler,
            repeats=body.repeats,
            paired_with=body.paired_with,
            declared_paths=body.declared_paths,
        )
    except ValueError as error:
        raise DomainValidationError(str(error)) from error
    repeats.launch(group)
    first = await runs.inspect(group.members[0].run_id)
    return RunLaunch(
        **first.model_dump(),
        repeat_group_id=group.id,
        run_ids=tuple(member.run_id for member in group.members),
    )


class BundleImported(BaseModel):
    run_id: UUID


@router.get(
    "/{run_id}/bundle",
    response_class=JSONResponse,
    responses={200: {"description": "The run as a portable JSON bundle."}},
)
async def export_run_bundle(run_id: UUID, db: DatabaseDep, checkpoints: bool = True) -> Response:
    """Everything the app stores about a finished or paused run, as one JSON document."""
    bundle = await BundleService(db).export(run_id, checkpoints=checkpoints)
    return JSONResponse(
        bundle,
        headers={"Content-Disposition": f'attachment; filename="simufish-run-{run_id}.json"'},
    )


@router.post("/bundles", response_model=BundleImported, status_code=201)
async def import_run_bundle(
    bundle: Annotated[dict[str, Any], Body()], db: DatabaseDep
) -> BundleImported:
    """Recreate a run from a bundle exported at the same schema revision."""
    return BundleImported(run_id=await BundleService(db).import_(bundle))


@router.get("/{run_id}", response_model=ManagedRunReport)
async def get_run(run_id: UUID, runs: RunServiceDep) -> ManagedRunReport:
    return await runs.inspect(run_id)


@router.post("/{run_id}/pause", response_model=ManagedRunReport, status_code=202)
async def pause_run(run_id: UUID, runs: RunServiceDep) -> ManagedRunReport:
    await runs.request(run_id, "paused")
    return await runs.inspect(run_id)


@router.post("/{run_id}/resume", response_model=ManagedRunReport, status_code=202)
async def resume_run(run_id: UUID, runs: RunServiceDep) -> ManagedRunReport:
    await runs.request(run_id, "running")
    return await runs.inspect(run_id)


@router.post("/{run_id}/cancel", response_model=ManagedRunReport, status_code=202)
async def cancel_run(run_id: UUID, runs: RunServiceDep) -> ManagedRunReport:
    await runs.request(run_id, "cancelled")
    return await runs.inspect(run_id)


@router.get("/{run_id}/config", response_model=RunProvenance)
async def get_config(run_id: UUID, runs: RunServiceDep) -> RunProvenance:
    return await runs.provenance(run_id)


@router.get("/{run_id}/config/diff/{other_id}", response_model=ConfigComparison)
async def diff_config(run_id: UUID, other_id: UUID, runs: RunServiceDep) -> ConfigComparison:
    return await runs.compare(run_id, other_id)


class CompareRuns(BaseModel):
    model_config = ConfigDict(extra="forbid")
    declared_paths: tuple[str, ...] = ()


@router.post("/{run_id}/compare/{other_id}", response_model=ConfigComparison)
async def compare_config(
    run_id: UUID, other_id: UUID, body: CompareRuns, runs: RunServiceDep
) -> ConfigComparison:
    """Validate configuration compatibility; execution uses paired repeat groups."""
    return await runs.compare(run_id, other_id, body.declared_paths)


@router.get("/repeats/{group_id}", response_model=RepeatResults)
async def get_repeat_results(group_id: UUID, runs: RunServiceDep) -> RepeatResults:
    return await RepeatService(runs).results(group_id)


class PairCondition(BaseModel):
    """Questions to ask on top of the control's; none makes an A-vs-A calibration."""

    model_config = ConfigDict(extra="forbid")
    questions: dict[str, str] = Field(default_factory=dict, max_length=20)

    @model_validator(mode="after")
    def bounded(self) -> PairCondition:
        if any(not 1 <= len(text) <= 2000 for text in self.questions.values()):
            raise ValueError("each question must be 1..2000 characters")
        return self


class PairedLaunch(BaseModel):
    group_id: UUID
    paired_with: UUID
    kind: str
    declared_paths: tuple[str, ...]
    run_ids: tuple[UUID, ...]


@router.post("/repeats/{group_id}/pair", response_model=PairedLaunch, status_code=201)
async def pair_condition(group_id: UUID, body: PairCondition, runs: RunServiceDep) -> PairedLaunch:
    """Launch a treatment or calibration group with the control's exact configuration."""
    repeats = RepeatService(runs)
    try:
        group = await repeats.pair(group_id, questions=body.questions)
    except ValueError as error:
        raise DomainValidationError(str(error)) from error
    repeats.launch(group)
    return PairedLaunch(
        group_id=group.id,
        paired_with=group_id,
        kind=group.kind,
        declared_paths=group.declared_paths,
        run_ids=tuple(member.run_id for member in group.members),
    )


@router.get("/repeats/{group_id}/divergence", response_model=DivergenceReport)
async def get_divergence(
    group_id: UUID, baseline_group_id: UUID, runs: RunServiceDep
) -> DivergenceReport:
    return await DivergenceService(runs).report(group_id, baseline_group_id)
