"""Managed, checkpointed runs with cooperative controls and scoped memory lifecycle."""

import asyncio
from typing import Any
from uuid import UUID

import structlog
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.graph.execution import ExecutionState, build_execution_graph
from app.agents.middleware import LLMPipeline
from app.core.errors import ConflictError, NotFoundError, ProvenanceConflictError
from app.core.logging import get_logger
from app.core.middleware import current_request_id
from app.domain.broadcast import BroadcastReceipt
from app.domain.deliberation import DeliberationBatch
from app.domain.halting import (
    ExecutionRecord,
    ExecutionReport,
    HaltingConfig,
    error_budget_exceeded,
    stop_reason,
)
from app.domain.provenance import (
    ConfigComparison,
    RunConfig,
    RunProvenance,
    config_diff,
    validate_intervention,
)
from app.domain.referee import RefereeConfig, RefereeState, initial_state
from app.domain.run_control import ControlIntent, ManagedRunReport, RunOptions
from app.domain.scheduling import Schedule, Scheduler, SchedulerAgent, SchedulerConfig
from app.domain.stream import StreamMessage
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.infra.models import ManagedRunRow
from app.infra.repositories.broadcast import BroadcastRepository
from app.infra.repositories.execution import ExecutionRepository
from app.infra.repositories.referee import RefereeRepository
from app.infra.repositories.run_control import RunControlRepository
from app.infra.repositories.stream import StreamRepository
from app.infra.run_lock import owns_run, run_lock
from app.llm.errors import BudgetExhaustedError, CacheMissError
from app.memory.semantic import SemanticMemoryLifecycle
from app.services.broadcast import BroadcastService
from app.services.deliberation import DeliberationService
from app.services.execution import ExecutionService
from app.services.provenance import capture_config

_log = get_logger("app.services.runs")
TERMINAL = {"completed", "stopped", "cancelled"}


class RunService:
    def __init__(
        self,
        db: Database,
        pipeline: LLMPipeline,
        deliberation: DeliberationService,
        broadcast: BroadcastService,
        checkpointer: BaseCheckpointSaver[Any],
        *,
        bus: RunEventBus,
        semantic: SemanticMemoryLifecycle | None = None,
        memory_runtime: dict[str, JsonValue] | None = None,
    ) -> None:
        self.db, self.pipeline, self.deliberation, self.broadcast = (
            db,
            pipeline,
            deliberation,
            broadcast,
        )
        self.bus, self.semantic = bus, semantic
        self.memory_runtime = dict(memory_runtime or {})
        self._reporter = ExecutionService(db, pipeline, deliberation, broadcast)
        self._tasks: dict[UUID, asyncio.Task[ExecutionReport]] = {}
        self._closed = False
        #: Set by close(): running runs pause at their next gate (a checkpoint).
        self._draining = False
        self.graph = build_execution_graph(
            {
                "prepare": self._prepare,
                "plan": self._plan,
                "propose": self._propose,
                "resolve": self._resolve,
                "deliver": self._deliver,
                "finish": self._finish,
            },
            self._control,
            checkpointer,
        )

    async def register(
        self,
        run: RefereeConfig,
        *,
        options: RunOptions | None = None,
        halting: HaltingConfig | None = None,
        scheduler: SchedulerConfig | None = None,
        session: AsyncSession | None = None,
    ) -> UUID:
        if self._closed:
            raise ConflictError("Run workers are shutting down.")
        run = RefereeConfig.model_validate_json(run.model_dump_json())
        options = RunOptions.model_validate_json((options or RunOptions()).model_dump_json())
        record = ExecutionRecord(
            run_id=run.run_id,
            halting=halting or HaltingConfig(),
            scheduler=scheduler or SchedulerConfig(seed=run.seed),
            carry_memory=options.carry_memory,
        )
        if record.scheduler.seed != run.seed:
            raise ValueError("scheduler seed must match run seed")
        if (set(options.action_risks) | set(options.questions)) - set(run.world.agent_ids):
            raise ValueError("run options name an unknown agent")
        if options.semantic_seed is not None:
            if not options.carry_memory:
                raise ValueError("a semantic seed requires carry_memory")
            if len({batch.id for batch in options.semantic_seed}) != len(options.semantic_seed):
                raise ValueError("duplicate semantic seed batch")
            if any(
                batch.world_id != run.world.id
                or batch.agent_id not in run.world.agent_ids
                or batch.source_run_id == run.run_id
                for batch in options.semantic_seed
            ):
                raise ValueError("semantic seed belongs to another world, agent or current run")
        if options.carry_memory and self.semantic is None:
            raise ValueError("carry_memory requires the semantic lifecycle")
        Scheduler(record.scheduler).select(
            [SchedulerAgent.from_profile(p) for p in run.world.agent_profiles], round_number=1
        )
        provenance = self._capture(run, record, options)
        if session is None:
            async with self.db.session() as local:
                identifier = await self.register(
                    run, options=options, halting=halting, scheduler=scheduler, session=local
                )
                await local.commit()
                return identifier
        await RefereeRepository(session, run.run_id).initialize(run)
        _, existing_state = await RefereeRepository(session, run.run_id).load(lock=True)
        control = RunControlRepository(session, run.run_id)
        existing = await control.get()
        if existing is not None:
            previous = await ExecutionRepository(session, run.run_id).get()
            if (
                existing.config_hash != provenance.config_hash
                or existing.options != options.model_dump(mode="json")
                or previous is None
                or previous.halting != record.halting
                or previous.scheduler != record.scheduler
            ):
                raise ConflictError("Run configuration is immutable.")
            return run.run_id
        if existing_state.round_number:
            raise ConflictError("Managed execution requires a fresh run.")
        if not await ExecutionRepository(session, run.run_id).start(record):
            raise ConflictError("Run already uses another execution lifecycle.")
        await control.add(options, provenance)

        return run.run_id

    async def report(self, run_id: UUID) -> ExecutionReport:
        await self._load(run_id)
        return await self._reporter.report(run_id)

    async def options(self, run_id: UUID) -> RunOptions:
        """The options a run was registered with."""
        _, _, row = await self._load(run_id)
        return RunOptions.model_validate(row.options)

    async def blueprint(self, run_id: UUID) -> tuple[RefereeConfig, ExecutionRecord, RunOptions]:
        """Everything a run was registered with, to register its exact twin."""
        run, record, row = await self._load(run_id)
        return run, record, RunOptions.model_validate(row.options)

    async def inspect(self, run_id: UUID) -> ManagedRunReport:
        _, _, row = await self._load(run_id)
        report = await self.report(run_id)
        return ManagedRunReport(
            **report.model_dump(),
            run_id=run_id,
            requested_action=row.intent,
            config_hash=row.config_hash,
        )

    def _capture(
        self, run: RefereeConfig, record: ExecutionRecord, options: RunOptions
    ) -> RunConfig:
        return capture_config(
            run, record, options, self.pipeline, self.deliberation, self.memory_runtime
        )

    async def provenance(self, run_id: UUID) -> RunProvenance:
        _, _, row = await self._load(run_id)
        if row.config is None or row.config_hash is None:
            raise ProvenanceConflictError(
                "Historical run has no recorded provenance; create a new run."
            )
        config = RunConfig.model_validate(row.config)
        if config.config_hash != row.config_hash:
            raise ProvenanceConflictError("Stored configuration hash does not match its payload.")
        return RunProvenance(run_id=run_id, config_hash=row.config_hash, config=config)

    async def _check_runtime(
        self, run: RefereeConfig, record: ExecutionRecord, row: ManagedRunRow
    ) -> None:
        saved = await self.provenance(run.run_id)
        current_config = self._capture(run, record, RunOptions.model_validate(row.options))
        if saved.config_hash != current_config.config_hash:
            raise ProvenanceConflictError(
                "Runtime configuration changed; restore it or create a new run."
            )

    async def compare(
        self, left: UUID, right: UUID, declared: tuple[str, ...] | None = None
    ) -> ConfigComparison:
        a, b = await self.provenance(left), await self.provenance(right)
        differences = config_diff(a.config, b.config)
        if declared is not None:
            try:
                validate_intervention(differences, declared)
            except ValueError as error:
                raise ConflictError(str(error)) from error
        return ConfigComparison(left=a, right=b, differences=differences)

    async def request(self, run_id: UUID, intent: ControlIntent) -> ExecutionReport:
        if self._closed:
            raise ConflictError("Run workers are shutting down.")
        async with self.db.session() as session:
            _run, record, row = await self._load(run_id, session=session, lock=True)
            if row.sealed and intent != "running":
                raise ConflictError(
                    "All rounds finished; semantic publication can only be resumed."
                )
            if record.status in TERMINAL and not (
                intent == "cancelled" and record.status == "cancelled"
            ):
                raise ConflictError("Terminal runs cannot be resumed or changed.")
            if intent == "running":
                await self._check_runtime(_run, record, row)
            if row.intent != intent:
                row.intent = intent
                row.revision += 1
            await session.commit()
        current = self._tasks.get(run_id)
        if intent in {"running", "cancelled"} and current is not None and not current.done():
            current.add_done_callback(lambda _: self.launch(run_id) if not self._closed else None)
        self.launch(run_id)
        return await self.report(run_id)

    def launch(self, run_id: UUID) -> None:
        if self._closed:
            raise ConflictError("Run workers are shutting down.")
        current = self._tasks.get(run_id)
        if current is not None and not current.done():
            return
        task = asyncio.create_task(
            self._drive(run_id, launched_by=current_request_id()), name=f"simulation:{run_id}"
        )
        self._tasks[run_id] = task

        def done(finished: asyncio.Task[ExecutionReport]) -> None:
            if self._tasks.get(run_id) is finished:
                del self._tasks[run_id]
            if not finished.cancelled() and (error := finished.exception()) is not None:
                _log.warning("run.worker_failed", run_id=str(run_id), error=type(error).__name__)

        task.add_done_callback(done)

    async def _drive(self, run_id: UUID, *, launched_by: str | None = None) -> ExecutionReport:
        # The task copied the launching request's log context; without this
        # every line of a 40-round run would claim that request's id and path.
        # The run id is the correlation key; the request that started it stays.
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            run_id=str(run_id), request_id=f"run:{run_id}", launched_by=launched_by
        )
        # A control request may arrive while another process is releasing a
        # just-interrupted worker. Do not lose that resume/cancel wakeup.
        while True:
            try:
                return await self.work(run_id)
            except ProvenanceConflictError:
                raise
            except ConflictError:
                _, record, row = await self._load(run_id)
                if record.status not in TERMINAL and (
                    row.intent == "cancelled"
                    or (record.status == "paused" and row.intent == "running")
                ):
                    await asyncio.sleep(0.1)
                    continue
                return await self.report(run_id)

    async def close(self, *, grace: float = 0.0) -> None:
        """Stop the workers; with `grace`, let in-flight runs pause cleanly first.

        Draining makes each running run's next gate pause it with reason
        `shutdown`: the graph interrupts there, so its state is checkpointed at a
        node boundary and nothing half-done is left to redo. The user's intent
        stays `running`, which is what `resume_interrupted` looks for on boot.
        A gate comes after every node, so a round's remaining node (seconds with
        real models) is the wait. Workers still busy after `grace` are
        cancelled; they resume from their last node's checkpoint instead.
        """
        self._closed = True
        self._draining = grace > 0
        tasks = list(self._tasks.values())
        if tasks and grace > 0:
            _log.info("runs.draining", runs=len(tasks), grace_seconds=grace)
            _, pending = await asyncio.wait(tasks, timeout=grace)
            if pending:
                _log.warning("runs.drain_timeout", cancelled=len(pending))
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    async def resume_interrupted(self) -> list[UUID]:
        """Relaunch runs a stopped process left behind; returns their ids.

        Two kinds: runs paused by a graceful shutdown, and runs still marked
        running or finalizing because the process died without one (they
        resume from the last node's checkpoint). Both only while the user's
        intent is still `running`; a user pause or cancel is left alone. Another
        live process owning a run keeps it: `work` takes the run lock.
        """
        async with self.db.session() as session:
            rows = await session.execute(
                text(
                    "SELECT e.run_id FROM simulation_executions e "
                    "JOIN managed_runs m ON m.run_id = e.run_id "
                    "WHERE m.intent = 'running' AND ("
                    "  e.record->>'status' IN ('running', 'finalizing')"
                    "  OR (e.record->>'status' = 'paused' AND e.record->>'reason' = 'shutdown')"
                    ") ORDER BY e.run_id"
                )
            )
            run_ids = [row[0] for row in rows]
        for run_id in run_ids:
            self.launch(run_id)
        if run_ids:
            _log.info("runs.resumed_on_boot", runs=[str(r) for r in run_ids])
        return run_ids

    async def work(self, run_id: UUID) -> ExecutionReport:
        async with run_lock(self.db, run_id) as owned:
            if not owned:
                raise ConflictError("Another worker owns this run.")
            run, record, row = await self._load(run_id)
            if record.status in TERMINAL:
                return await self.report(run_id)
            # Cancellation is always possible, including after a deployment. New
            # model work requires exactly the policy recorded at registration.
            if row.intent != "cancelled":
                try:
                    await self._check_runtime(run, record, row)
                except ProvenanceConflictError as error:
                    await self._pause_error(run_id, type(error).__name__)
                    _, _, latest = await self._load(run_id)
                    if latest.intent == "cancelled":
                        await self._complete(run_id, "cancelled")
                        return await self.report(run_id)
                    raise
            async with self.db.session() as session:
                _, world_state = await RefereeRepository(session, run_id).load(lock=True)
                await BroadcastRepository(session, run_id).recover_owned_delivery(
                    world_state.round_number
                )
                await session.commit()
            if row.intent == "cancelled":
                await self._complete(run_id, "cancelled")
                return await self.report(run_id)
            if row.intent == "paused" and record.status == "paused":
                return await self.report(run_id)
            config = {
                "configurable": {"thread_id": f"simulation:{run_id}"},
                "recursion_limit": record.halting.max_rounds * 8 + 100,
            }
            snapshot = await self.graph.aget_state(config)
            interrupted = any(t.interrupts for t in snapshot.tasks)
            if interrupted and row.intent == "paused":
                return await self.report(run_id)
            value: Any = (
                {"run_id": str(run_id), "next_stage": "plan", "reason": None, "pause_reason": None}
                if not snapshot.values
                else (Command(resume=True) if interrupted else None)
            )
            current = asyncio.current_task()
            assert current is not None
            watcher = asyncio.create_task(
                self._watch_cancel(run_id, current), name=f"cancel-watch:{run_id}"
            )
            try:
                while True:
                    await self.graph.ainvoke(value, config, durability="sync")
                    _, latest_record, latest_row = await self._load(run_id)
                    latest_graph = await self.graph.aget_state(config)
                    if (
                        latest_row.intent == "running"
                        and latest_record.status == "paused"
                        and not self._draining
                        and any(t.interrupts for t in latest_graph.tasks)
                    ):
                        value = Command(resume=True)
                        continue
                    break
            except asyncio.CancelledError:
                if not owns_run(run_id):
                    raise
                _, _, latest = await self._load(run_id)
                if latest.intent == "cancelled":
                    await self._complete(run_id, "cancelled")
                else:
                    raise
            except Exception as error:
                if not owns_run(run_id):
                    raise ConflictError("Run worker ownership was lost.") from error
                _, _, latest = await self._load(run_id)
                if latest.intent == "cancelled":
                    await self._complete(run_id, "cancelled")
                else:
                    await self._pause_error(run_id, type(error).__name__)
                    raise
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            return await self.report(run_id)

    async def _watch_cancel(self, run_id: UUID, worker: asyncio.Task[Any]) -> None:
        while True:
            await asyncio.sleep(0.1)
            async with self.db.session() as session:
                row = await RunControlRepository(session, run_id).get()
            if row is not None and row.intent == "cancelled":
                worker.cancel()
                return

    async def _load(
        self, run_id: UUID, *, session: AsyncSession | None = None, lock: bool = False
    ) -> tuple[RefereeConfig, ExecutionRecord, ManagedRunRow]:
        if session is None:
            async with self.db.session() as local:
                return await self._load(run_id, session=local, lock=lock)
        try:
            run, _ = await RefereeRepository(session, run_id).load(lock=lock)
        except ValueError as error:
            raise NotFoundError("Managed run not found.") from error
        row = await RunControlRepository(session, run_id).get()
        if row is None:
            raise NotFoundError("Managed run not found.")
        record = await ExecutionRepository(session, run_id).get()
        assert record is not None
        return run, record, row

    async def _prepare(self, state: ExecutionState) -> dict[str, Any]:
        run, _, row = await self._load(UUID(state["run_id"]))
        if self.semantic is not None:
            options = RunOptions.model_validate(row.options)
            if options.semantic_seed is not None:
                await self.semantic.prepare_run(
                    run_id=run.run_id,
                    world_id=run.world.id,
                    agents=run.world.agent_ids,
                    carry_memory=options.carry_memory,
                    semantic_seed=options.semantic_seed,
                )
            else:
                await self.semantic.prepare_run(
                    run_id=run.run_id,
                    world_id=run.world.id,
                    agents=run.world.agent_ids,
                    carry_memory=options.carry_memory,
                )
        return {"next_stage": "plan"}

    async def _control(self, state: ExecutionState, resumed: bool) -> str:
        run_id = UUID(state["run_id"])
        async with self.db.session() as session:
            _, record, row = await self._load(run_id, session=session, lock=True)
            if row.intent == "cancelled":
                return "cancelled"
            shutdown = self._draining and row.intent == "running"
            pause = (
                (not resumed and (state.get("pause_reason") or record.status == "paused"))
                or row.intent == "paused"
                or shutdown
            )
            if pause:
                reason = state.get("pause_reason") or (
                    "shutdown" if shutdown and record.status != "paused" else None
                )
                reason = reason or record.reason or "user_pause"
                if record.status != "paused":
                    # A shutdown pause is the process's, not the user's: their
                    # intent stays `running`, so the run resumes on boot.
                    if row.intent != "paused" and not shutdown:
                        row.intent = "paused"
                        row.revision += 1
                    await RunControlRepository(session, run_id).save_record(
                        record.model_copy(update={"status": "paused", "reason": reason})
                    )
                    if reason in {"error_budget", "delivery_error"}:
                        _, current = await RefereeRepository(session, run_id).load()
                        await StreamRepository(session, run_id).append(
                            [
                                StreamMessage(
                                    key=f"pause-error:{row.revision}",
                                    kind="error",
                                    round_number=current.round_number,
                                    data={"reason": reason, "status": "paused"},
                                )
                            ]
                        )
                await session.commit()
                self.bus.notify(run_id)
                return "paused"
            if state.get("reason") in {"max_rounds", "convergence"}:
                # Seal the finished simulation under the same lock as controls.
                # Learning publication may be retried after a crash, but cancel
                # cannot turn an already published source into a cancelled run.
                row.sealed = True
                await RunControlRepository(session, run_id).save_record(
                    record.model_copy(update={"status": "finalizing", "reason": state["reason"]})
                )
            elif record.status != "running" or record.reason is not None:
                await RunControlRepository(session, run_id).save_record(
                    record.model_copy(
                        update={"status": "running", "reason": None, "error_code": None}
                    )
                )
            await session.commit()
        return "running"

    async def _recent(
        self, run: RefereeConfig, limit: int
    ) -> tuple[tuple[BroadcastReceipt, ...], RefereeState]:
        """The last `limit` receipts and the state after them, without the full trace."""
        async with self.db.session() as session:
            trace = await ExecutionRepository(session, run.run_id).recent(limit)
        return trace, (trace[-1].snapshot.result.state if trace else initial_state(run))

    async def _plan(self, state: ExecutionState) -> dict[str, Any]:
        run_id = UUID(state["run_id"])
        run, record, _ = await self._load(run_id)
        trace, final_state = await self._recent(run, 1)
        prior = trace[-1].snapshot if trace else None
        history = prior.last_selected_rounds if prior else {}
        schedule = Scheduler(record.scheduler).select(
            [
                SchedulerAgent.from_profile(p, last_selected_round=history.get(p.agent_id))
                for p in run.world.agent_profiles
            ],
            round_number=final_state.round_number + 1,
        )
        async with self.db.session() as session:
            await StreamRepository(session, run_id).append(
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
        self.bus.notify(run_id)
        return {"schedule": schedule.model_dump(mode="json"), "batch": {}, "reason": None}

    async def _propose(self, state: ExecutionState) -> dict[str, Any]:
        run_id = UUID(state["run_id"])
        run, _, row = await self._load(run_id)
        trace, final_state = await self._recent(run, 1)
        options = RunOptions.model_validate(row.options)
        history = trace[-1].snapshot.last_action_rounds if trace else {}
        try:
            batch = await self.deliberation.deliberate(
                run,
                final_state,
                Schedule.model_validate(state["schedule"]),
                action_risks=options.action_risks,
                questions=options.questions,
                last_action_rounds=history,
                persona_controls=options.persona_controls,
                **({"paired_randomness": True} if options.paired_randomness else {}),
            )
        except BudgetExhaustedError:
            return {"reason": "budget_exhausted", "batch": {}}
        return {"batch": batch.model_dump(mode="json")}

    async def _resolve(self, state: ExecutionState) -> dict[str, Any]:
        if state.get("reason"):
            return {"next_stage": "deliver"}
        batch = DeliberationBatch.model_validate(state["batch"])
        await self.broadcast.resolve_and_broadcast(
            batch, Schedule.model_validate(state["schedule"]), deliver_memory=False
        )
        self.bus.notify(batch.request.run_id)
        return {
            "next_stage": "deliver",
            "reason": "budget_exhausted" if batch.budget_exhausted else None,
            "pause_reason": "error_budget"
            if not batch.budget_exhausted
            and error_budget_exceeded(batch.failed_turns, len(batch.turns))
            else None,
        }

    async def _deliver(self, state: ExecutionState) -> dict[str, Any]:
        run_id = UUID(state["run_id"])
        number = Schedule.model_validate(state["schedule"]).round_number
        try:
            await self.broadcast.retry_memory(run_id, number)
        except BudgetExhaustedError:
            return {"reason": "budget_exhausted"}
        except CacheMissError:
            raise
        except Exception:
            return {"pause_reason": "delivery_error", "next_stage": "deliver"}
        self.bus.notify(run_id)
        run, record, _ = await self._load(run_id)
        trace, _ = await self._recent(run, 3)
        snapshots = tuple(r.snapshot for r in trace)
        # A resumed failed round was explicitly inspected; do not pause it again
        # after retrying delivery. The next round gets a fresh error-budget check.
        reason = stop_reason(
            snapshots,
            config=record.halting,
            roster=run.world.agent_ids,
            budget_exhausted=await self.pipeline.router.budget.remaining(run_id) == 0,
        )
        if reason == "error_budget":
            reason = "max_rounds" if number >= record.halting.max_rounds else None
        return {"reason": reason, "pause_reason": None, "next_stage": "plan"}

    async def _finish(self, state: ExecutionState) -> dict[str, Any]:
        run_id = UUID(state["run_id"])
        reason = state.get("reason")
        assert reason is not None
        if reason in {"max_rounds", "convergence"} and self.semantic is not None:
            run, _, _ = await self._load(run_id)
            _, final_state = await self._recent(run, 1)
            await self.semantic.finish_run(
                run_id=run_id,
                world_id=run.world.id,
                agents=run.world.agent_ids,
                final_round=final_state.round_number,
            )
        await self._complete(run_id, reason)
        return {}

    async def _complete(self, run_id: UUID, reason: str) -> None:
        status = (
            "cancelled"
            if reason == "cancelled"
            else ("stopped" if reason == "budget_exhausted" else "completed")
        )
        async with self.db.session() as session:
            _, record, _ = await self._load(run_id, session=session, lock=True)
            report = await ExecutionRepository(session, run_id).trace()
            number = report[-1].snapshot.result.round_number if report else 0
            completed = record.model_copy(
                update={"status": status, "reason": reason, "error_code": None}
            )
            await RunControlRepository(session, run_id).save_record(completed)
            messages = []
            if reason == "budget_exhausted":
                messages.append(
                    StreamMessage(
                        key="stop_error",
                        kind="error",
                        round_number=number,
                        data={"reason": reason, "status": status},
                    )
                )
            messages.append(
                StreamMessage(
                    key="run_done",
                    kind="run_done",
                    round_number=number,
                    data=completed.model_dump(mode="json"),
                )
            )
            await StreamRepository(session, run_id).append(messages)
            await session.commit()
        self.bus.notify(run_id)

    async def _pause_error(self, run_id: UUID, code: str) -> None:
        async with self.db.session() as session:
            _, record, row = await self._load(run_id, session=session, lock=True)
            if row.intent == "cancelled":
                return
            row.intent = "paused"
            row.revision += 1
            await RunControlRepository(session, run_id).save_record(
                record.model_copy(
                    update={"status": "paused", "reason": "execution_error", "error_code": code}
                )
            )
            _, world_state = await RefereeRepository(session, run_id).load()
            await StreamRepository(session, run_id).append(
                [
                    StreamMessage(
                        key=f"control-error:{row.revision}",
                        kind="error",
                        round_number=world_state.round_number,
                        data={"reason": "execution_error", "code": code, "status": "paused"},
                    )
                ]
            )
            await session.commit()
        self.bus.notify(run_id)
