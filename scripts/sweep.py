"""Export four-point paired sensitivity curves; scripted controls by default."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.domain.sensitivity import SweepPlan, SweepRefs, SweepReport, render_sweep
from app.services.runs import RunService
from app.services.sensitivity import SensitivityService

from scripts.experiment_cleanup import cleanup_groups
from scripts.sweep_controls import plans, service


async def execute(args: argparse.Namespace, runs: RunService, saver: Any = None) -> None:
    if args.plan:
        raw = json.loads(args.plan.read_text())
        selected = tuple(
            SweepPlan.model_validate(p) for p in (raw if isinstance(raw, list) else [raw])
        )
    else:
        selected = plans()
    hashes = [p.plan_hash for p in selected]
    if len(set(hashes)) != len(hashes):
        raise ValueError("Duplicate sweep plans")
    saved = json.loads(args.manifest.read_text()) if args.manifest else None
    if saved and saved["plans"] != hashes:
        raise ValueError("Manifest belongs to a different set of sweep plans")
    if saved and args.mode != "recorded" and saved["mode"] != args.mode:
        raise ValueError("Resume backend differs from the original manifest")
    mode = saved["mode"] if saved else args.mode
    scope = "scripted_controls" if mode == "scripted" else "live"
    current_fixture = (
        hashlib.sha256(
            await asyncio.to_thread(Path(__file__).with_name("sweep_controls.py").read_bytes)
        ).hexdigest()
        if mode == "scripted"
        else None
    )
    fixture = saved.get("fixture_version") if saved else current_fixture
    if saved and args.mode == "scripted" and fixture != current_fixture:
        raise ValueError("Controlled fixture changed; restore its original version to resume")
    known = {k: SweepRefs.model_validate(v) for k, v in saved["refs"].items()} if saved else {}
    if set(known) - set(hashes) or any(key != ref.plan_hash for key, ref in known.items()):
        raise ValueError("Manifest references groups outside the declared sweep plans")
    journal = args.output.with_suffix(".refs.json")
    reports: list[SweepReport] = []
    for plan in selected:

        async def save(refs: SweepRefs, key: str = plan.plan_hash) -> None:
            known[key] = refs
            journal.parent.mkdir(parents=True, exist_ok=True)
            temporary = journal.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(
                    {
                        "mode": mode,
                        "plans": hashes,
                        "fixture_version": fixture,
                        "refs": {k: v.model_dump(mode="json") for k, v in known.items()},
                    },
                    indent=2,
                )
                + "\n"
            )
            temporary.replace(journal)

        print(f"sweep: {plan.name}; {len(plan.values)} values x {plan.repeats} repeats", flush=True)
        report = await SensitivityService(runs).run(
            plan,
            scope=scope,
            refs=known.get(plan.plan_hash),
            execute=args.mode != "recorded",
            save=save,
        )
        reports.append(report)
        print(
            f"complete={report.complete}: "
            + ", ".join(
                f"{p.value}: {next(iter(p.summary.values())).mean if p.summary else 'unqualified'}"
                for p in report.points
            ),
            flush=True,
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    intro = (
        "# Sensitivity response curves\n\n"
        "Means and observed ranges are descriptive; paired deltas use the same seeds.\n\n"
    )
    if scope == "scripted_controls":
        intro += (
            "Controlled decisions, synthetic embeddings and fixed initial memories; actual "
            "Postgres retrieval, composite scoring and referee execution. "
            "These curves do not establish real-model or population sensitivity.\n\n"
        )
    args.output.write_text(intro + "\n".join(render_sweep(r) for r in reports))
    args.output.with_suffix(".json").write_text(
        json.dumps(
            {"fixture_version": fixture, "reports": [r.model_dump(mode="json") for r in reports]},
            indent=2,
        )
        + "\n"
    )
    args.output.with_suffix(".plan.json").write_text(
        json.dumps([p.model_dump(mode="json") for p in selected], indent=2) + "\n"
    )
    if args.mode == "scripted" and not args.keep_runs:
        assert saver is not None
        await cleanup_groups(
            runs, saver, [identifier for ref in known.values() for identifier in ref.groups]
        )
        journal.unlink(missing_ok=True)
    print(f"Report: {args.output}")


async def main(args: argparse.Namespace) -> None:
    if args.mode == "scripted":
        async with service() as (runs, saver):
            await execute(args, runs, saver)
    else:
        from app.core.config import Settings
        from app.main import create_app

        app = create_app(Settings(llm_mode="live" if args.mode == "live" else "replay_only"))
        async with app.router.lifespan_context(app):
            await execute(args, app.state.runs)


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("scripted", "live", "recorded"), default="scripted")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--keep-runs", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(f"docs/results/sensitivity-{datetime.now(UTC).date()}.md"),
    )
    args = parser.parse_args()
    if args.mode != "scripted" and not args.plan:
        parser.error("--plan is required for live/recorded analysis")
    if args.mode == "recorded" and not args.manifest:
        parser.error("--manifest is required for recorded analysis")
    asyncio.run(main(args))


if __name__ == "__main__":
    cli()
