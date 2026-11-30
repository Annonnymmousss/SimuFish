"""Round execution with durable stream publication. Interactive resume remains 10.7."""

from collections.abc import Mapping
from typing import Literal
from uuid import UUID

from app.agents.middleware import LLMPipeline
from app.domain.broadcast import RoundSnapshot, TokenUsage
from app.domain.halting import (
    ExecutionRecord,
    ExecutionReport,
    HaltingConfig,
    StopReason,
    stop_reason,
)
from app.domain.referee import RefereeConfig, initial_state
from app.domain.scheduling import Scheduler, SchedulerAgent, SchedulerConfig
from app.domain.stream import StreamMessage
from app.domain.world import ActionName
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.infra.repositories.execution import ExecutionRepository
from app.infra.repositories.referee import RefereeRepository
from app.infra.repositories.stream import StreamRepository
from app.llm.errors import BudgetExhaustedError, CacheMissError
from app.services.broadcast import BroadcastService
from app.services.deliberation import DeliberationService
from app.services.referee import RefereeService, RoundConflict


class ExecutionInProgress(RuntimeError):
    """An existing executor owns this run; do not silently start another one."""


class ExecutionService:
    def __init__(
        self,
        db: Database,
        pipeline: LLMPipeline,
        deliberation: DeliberationService,
        broadcast: BroadcastService,
        *,
        bus: RunEventBus | None = None,
    ) -> None:
        self._db, self._pipeline = db, pipeline
        self._deliberation, self._broadcast = deliberation, broadcast
        self._bus = bus

    async def report(self, run_id: UUID) -> ExecutionReport:
        async with self._db.session() as session:
            repo = ExecutionRepository(session, run_id)
            record = await repo.get()
            if record is None:
                raise ValueError("run has no execution")
            run, _ = await RefereeRepository(session, run_id).load()
            trace = await repo.trace()
        return ExecutionReport(
            execution=record,
            run=run,
            initial_state=initial_state(run),
            trace=trace,
            usage=TokenUsage.of(await self._pipeline.router.ledger.entries_for_run(run_id)),
        )

    async def execute(
        self,
        run: RefereeConfig,
        *,
        halting: HaltingConfig | None = None,
        scheduler: SchedulerConfig | None = None,
        action_risks: Mapping[str, Mapping[ActionName, float]],
        questions: Mapping[str, str] | None = None,
    ) -> ExecutionReport:
        run = RefereeConfig.model_validate_json(run.model_dump_json())
        record = ExecutionRecord(
            run_id=run.run_id,
            halting=halting or HaltingConfig(),
            scheduler=scheduler or SchedulerConfig(seed=run.seed),
        )
        if record.scheduler.seed != run.seed:
            raise ValueError("scheduler seed must match the run seed")
        profiles = run.world.agent_profiles
        risks = {a: dict(values) for a, values in action_risks.items()}
        questions = dict(questions or {})
        if (set(risks) | set(questions)) - set(run.world.agent_ids):
            raise ValueError("executor inputs name an agent outside the run")
        selector = Scheduler(record.scheduler)
        # Validate fairness/cadence before claiming execution or invoking providers.
        selector.select([SchedulerAgent.from_profile(p) for p in profiles], round_number=1)
        await RefereeService(self._db).initialize(run)
        async with self._db.session() as session:
            repo = ExecutionRepository(session, run.run_id)
            _, state = await RefereeRepository(session, run.run_id).load(lock=True)
            previous = await repo.get()
            if previous is not None:
                if previous.halting != record.halting or previous.scheduler != record.scheduler:
                    raise RoundConflict("execution policy is immutable")
                if previous.status == "running":
                    raise ExecutionInProgress("run already has an executor; inspect its report")
            else:
                if state.round_number:
                    raise RoundConflict("executor requires a fresh run")
                if not await repo.start(record):
                    raise ExecutionInProgress("run already has an executor")
            await session.commit()
        if previous is not None:
            return await self.report(run.run_id)

        snapshots: tuple[RoundSnapshot, ...] = ()
        selected: dict[str, int] = {}
        acted: dict[str, int] = {}
        while True:
            schedule = selector.select(
                [
                    SchedulerAgent.from_profile(p, last_selected_round=selected.get(p.agent_id))
                    for p in profiles
                ],
                round_number=state.round_number + 1,
            )
            async with self._db.session() as session:
                await StreamRepository(session, run.run_id).append(
                    [
                        StreamMessage(
                            key=f"round_started:{schedule.round_number}",
                            kind="round_started",
                            round_number=schedule.round_number,
                            data=schedule.model_dump(mode="json"),
                        )
                    ]
                )
                await session.commit()
            self._notify(run.run_id)
            try:
                batch = await self._deliberation.deliberate(
                    run,
                    state,
                    schedule,
                    action_risks=risks,
                    last_action_rounds=acted,
                    questions=questions,
                )
            except BudgetExhaustedError as error:
                return await self._finish(record, "budget_exhausted", type(error).__name__)
            # Freeze all valid proposals, including explicit failed waits. No model
            # call follows a collected budget signal or an error-budget violation.
            receipt = await self._broadcast.resolve_and_broadcast(
                batch, schedule, deliver_memory=False
            )
            self._notify(run.run_id)
            snapshots = (*snapshots[-2:], receipt.snapshot)
            reason = stop_reason(
                snapshots,
                config=record.halting,
                roster=run.world.agent_ids,
                budget_exhausted=batch.budget_exhausted,
            )
            if reason in {"budget_exhausted", "error_budget"}:
                return await self._finish(record, reason)
            try:
                receipt = await self._broadcast.retry_memory(run.run_id, schedule.round_number)
            except BudgetExhaustedError as error:
                return await self._finish(record, "budget_exhausted", type(error).__name__)
            except CacheMissError:
                # A missing recording is an actionable replay failure, never a
                # simulated outcome or a provider outage.
                raise
            except Exception as error:
                return await self._finish(record, "delivery_error", type(error).__name__)
            self._notify(run.run_id)
            snapshots = (*snapshots[:-1], receipt.snapshot)
            # Already-admitted concurrent calls can exceed the threshold. Stop at
            # this boundary even if the last successful response crossed it.
            exhausted = await self._pipeline.router.budget.remaining(run.run_id) == 0
            reason = stop_reason(
                snapshots,
                config=record.halting,
                roster=run.world.agent_ids,
                budget_exhausted=exhausted,
            )
            if reason is not None:
                return await self._finish(record, reason)
            state = receipt.snapshot.result.state
            selected, acted = (
                receipt.snapshot.last_selected_rounds,
                receipt.snapshot.last_action_rounds,
            )

    async def _finish(
        self, record: ExecutionRecord, reason: StopReason, error_code: str | None = None
    ) -> ExecutionReport:
        status: Literal["completed", "stopped", "paused"] = "completed"
        if reason in {"error_budget", "delivery_error"}:
            status = "paused"
        elif reason == "budget_exhausted":
            status = "stopped"
        stopped = record.model_copy(
            update={"status": status, "reason": reason, "error_code": error_code}
        )
        async with self._db.session() as session:
            _, state = await RefereeRepository(session, record.run_id).load(lock=True)
            await ExecutionRepository(session, record.run_id).finish(stopped)
            messages = []
            if reason in {"budget_exhausted", "error_budget", "delivery_error"}:
                messages.append(
                    StreamMessage(
                        key="stop_error",
                        kind="error",
                        round_number=state.round_number,
                        data={"reason": reason, "code": error_code, "status": status},
                    )
                )
            messages.append(
                StreamMessage(
                    key="run_done",
                    kind="run_done",
                    round_number=state.round_number,
                    data=stopped.model_dump(mode="json"),
                )
            )
            await StreamRepository(session, record.run_id).append(messages)
            await session.commit()
        self._notify(record.run_id)
        return await self.report(record.run_id)

    def _notify(self, run_id: UUID) -> None:
        if self._bus is not None:
            self._bus.notify(run_id)
