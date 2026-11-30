"""Run the Phase 11.4 matrix, or inspect durable cohorts without new model calls."""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from app.agents.graph.checkpointer import checkpointer
from app.core.config import Settings
from app.domain.audit import AuditClaim
from app.domain.robustness import AuditPlan, AuditRefs, render_markdown
from app.domain.run_control import RunOptions
from app.infra.db import Base, Database
from app.infra.event_bus import RunEventBus
from app.infra.models import RefereeRunRow, RepeatGroupRow
from app.services.audit import AuditService
from app.services.runs import RunService
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import delete


def scripted_plan() -> AuditPlan:
    from tests.unit.test_referee import config

    return AuditPlan(
        run=config(),
        treatment=RunOptions(questions={"seller": "Raise the product price"}),
        declared_paths=("/options/questions/seller",),
        claims=(
            AuditClaim(
                name="The intervention raises the terminal Product price",
                kind="terminal_delta_positive",
                metric="price:Product",
            ),
            AuditClaim(
                name="The first accepted price change occurs in round 2",
                kind="first_action_round",
                action="price_change",
                expected_round=2,
            ),
        ),
    )


@asynccontextmanager
async def scripted_service() -> AsyncIterator[tuple[RunService, AsyncPostgresSaver]]:
    # Controlled responses only: the app's actual referee, graphs, memory delivery,
    # provenance, ledger and calibration still run on Postgres. No credentials used.
    from tests.integration.test_broadcast import pipeline_for
    from tests.integration.test_divergence import PriceTurns
    from tests.integration.test_run_controls import manager

    settings = Settings()
    db = Database(settings.database_url)
    pipeline, models = pipeline_for(db)
    # These providers are in-process stubs. Remove their synthetic daily cap;
    # never override the production/live registry or its persisted counters.
    registry = pipeline.router._pool.registry
    registry._specs = {
        name: replace(spec, rpm=100_000, tpm=1_000_000_000, rpd=100_000)
        for name, spec in registry._specs.items()
    }
    bus = RunEventBus()
    try:
        async with checkpointer(settings) as saver:
            yield manager((db, pipeline, models, bus, saver), PriceTurns()), saver
    finally:
        bus.close()
        await db.dispose()


async def cleanup(
    service: AuditService, saver: AsyncPostgresSaver, refs: tuple[AuditRefs, ...]
) -> None:
    """Delete only cohorts created by this scripted audit after exporting evidence."""
    identifiers = [
        identifier
        for ref in refs
        for identifier in (ref.control, ref.calibration, ref.holdout, ref.treatment)
    ]
    run_ids = [
        member.run_id
        for identifier in identifiers
        for member in (await service.repeats.get(identifier)).members
    ]
    async with service.runs.db.session() as session:
        # Children precede parents: the self-FK deliberately forbids deleting a
        # baseline that any other experiment still references.
        for identifier in reversed(identifiers):
            await session.execute(delete(RepeatGroupRow).where(RepeatGroupRow.id == identifier))
        await session.execute(delete(RefereeRunRow).where(RefereeRunRow.run_id.in_(run_ids)))
        # Auxiliary tables have no referee FK; memory links cascade from memories.
        for table in Base.metadata.sorted_tables:
            if "run_id" in table.c and table.name not in {
                "referee_runs",
                "referee_balances",
                "referee_rounds",
                "referee_entries",
                "simulation_rounds",
                "simulation_executions",
                "run_stream",
                "managed_runs",
            }:
                await session.execute(delete(table).where(table.c.run_id.in_(run_ids)))
        await session.commit()
    for run_id in run_ids:
        await saver.adelete_thread(f"simulation:{run_id}")


async def execute(
    args: argparse.Namespace, runs: RunService, saver: AsyncPostgresSaver | None = None
) -> None:
    plan = AuditPlan.model_validate_json(args.plan.read_text()) if args.plan else scripted_plan()
    journal = args.output.with_suffix(".refs.json")
    saved = json.loads(args.manifest.read_text()) if args.manifest else None
    if saved and saved["plan_hash"] != plan.plan_hash:
        raise ValueError("Manifest belongs to a different audit plan")
    refs = tuple(AuditRefs.model_validate(r) for r in saved["refs"]) if saved else ()
    if saved and args.mode != "recorded" and saved["scope"] != args.mode:
        raise ValueError("Resume backend must match the saved manifest")
    scope = (
        "scripted_controls"
        if args.mode == "scripted"
        else (saved["scope"] if args.mode == "recorded" else "live")
    )

    # Compare the persisted marker above using CLI modes, not report labels.
    async def save(values: tuple[AuditRefs, ...]) -> None:
        nonlocal refs
        refs = values
        journal.parent.mkdir(parents=True, exist_ok=True)
        temporary = journal.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "plan_hash": plan.plan_hash,
                    "scope": args.mode,
                    "refs": [r.model_dump(mode="json") for r in values],
                },
                indent=2,
            )
            + "\n"
        )
        temporary.replace(journal)
        print(f"audit {len(values)}/18: {values[-1].variant.name}", flush=True)

    report = await AuditService(runs).run(
        plan,
        scope=("scripted_controls" if scope == "scripted" else scope),
        refs=refs,
        execute=args.mode != "recorded",
        save=save,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render_markdown(report))
    args.output.with_suffix(".plan.json").write_text(plan.model_dump_json(indent=2) + "\n")
    args.output.with_suffix(".json").write_text(report.model_dump_json(indent=2) + "\n")
    print(f"complete={report.complete}: " + ", ".join(f.label for f in report.findings))
    if args.mode == "scripted" and not args.keep_runs:
        assert saver is not None
        await cleanup(AuditService(runs), saver, refs)
        journal.unlink(missing_ok=True)
    print(f"Report: {args.output}")


async def main(args: argparse.Namespace) -> None:
    if args.mode == "scripted":
        async with scripted_service() as (runs, saver):
            await execute(args, runs, saver)
    else:
        from app.main import create_app

        app = create_app(Settings(llm_mode="live" if args.mode == "live" else "replay_only"))
        async with app.router.lifespan_context(app):
            await execute(args, app.state.runs)


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("scripted", "live", "recorded"), default="scripted")
    parser.add_argument(
        "--plan", type=Path, help="Reviewed AuditPlan JSON; required for live/recorded"
    )
    parser.add_argument(
        "--manifest", type=Path, help="Resume cohorts, or inspect them with --mode recorded"
    )
    parser.add_argument(
        "--keep-runs", action="store_true", help="Retain scripted cohorts for inspection/resume"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(f"docs/results/robustness-{datetime.now(UTC).date()}.md"),
    )
    args = parser.parse_args()
    if args.mode != "scripted" and not args.plan:
        parser.error("--plan is required for live/recorded runs")
    if args.mode == "recorded" and not args.manifest:
        parser.error("--manifest is required for read-only recorded audit")
    asyncio.run(main(args))


if __name__ == "__main__":
    cli()
