"""Record/replay the fixed Phase-9 population probes, one resumable stage at a time."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.core.config import LLMMode, Settings
from app.llm.cache import FileCacheStore
from app.llm.ledger import InMemoryLedger
from app.llm.limits import ModelLimiter, RateLimiter
from app.llm.pool import ProviderPool
from app.llm.registry import ModelRegistry, ModelSpec
from app.llm.router import ModelRouter
from tests.evals.persona_benchmark import CASES, profiles, reflected_core
from tests.evals.persona_outcomes import AvailabilityOutcomes

RECORDINGS = Path("tests/evals/fixtures/persona_population")
OUTPUT = Path("docs/results/persona-population.json")


class BenchmarkLimiter(RateLimiter):
    """Keep admission below advertised TPM to allow for burst/estimation variance."""

    def for_spec(self, spec: ModelSpec) -> ModelLimiter:
        conservative = replace(spec, tpm=max(1, int(spec.tpm * 0.65)) if spec.tpm else None)
        return super().for_spec(conservative)


def save(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    # Keep recorded evaluation artifacts within the repository's 512 KiB limit.
    # The companion Markdown report provides the readable presentation.
    temporary.write_text(json.dumps(report, separators=(",", ":"), sort_keys=True) + "\n")
    temporary.replace(path)


def manifest() -> dict[str, Any]:
    registry = PromptRegistry()
    value = {
        "schema_version": 2,
        "profiles": [p.model_dump(mode="json") for p in profiles()],
        "cases": [asdict(c) for c in CASES],
        "models": {
            t: ModelRegistry().for_task(t).name for t in ("persona_turn", "reflection", "judge")
        },
        "prompts": {
            n: registry.get(n).version
            for n in (
                "persona.turn",
                "persona.decide",
                "memory.reflect_questions",
                "memory.reflect_synthesize",
                "memory.core_update",
            )
        },
        "seed": 91,
        "round": 5,
        "countermeasure": "source-aware packing; neutral framing in both main arms",
        "packing_policy": {"version": "source-aware-v1", "baseline": False, "source_aware": True},
        "framing_ablation": (
            "five influencer probes, source-aware in both; optional "
            "forced-choice/stake/full-scale prompt"
        ),
    }
    return {
        **value,
        "sha256": hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest(),
    }


async def run_stage(
    stage: str,
    *,
    mode: LLMMode = "replay_only",
    output: Path = OUTPUT,
    recordings: Path = RECORDINGS,
    limiter: RateLimiter | None = None,
) -> dict[str, Any]:
    current = await asyncio.to_thread(manifest)
    report: dict[str, Any] = (
        json.loads(await asyncio.to_thread(output.read_text))
        if await asyncio.to_thread(output.exists)
        else {"manifest": current, "stages": {}, "costs": {}}
    )
    if report["manifest"] != current:
        raise ValueError(
            "report manifest changed; use a new output file rather than mixing experiments"
        )
    outcomes = await asyncio.to_thread(
        AvailabilityOutcomes, recordings / "availability-outcomes.json", current["sha256"]
    )
    ledger = InMemoryLedger()
    settings = Settings().model_copy(
        update={"llm_mode": mode, "llm_failover": False, "llm_provider_override": None}
    )
    pipeline = LLMPipeline(
        ModelRouter(
            settings,
            ProviderPool(settings),
            cache_store=FileCacheStore(recordings),
            ledger=ledger,
            limiter=limiter or BenchmarkLimiter(),
        )
    )
    report.pop("error", None)
    report.pop("analysis", None)
    await asyncio.to_thread(
        output.with_suffix(".md").write_text,
        f"# Persona behavior benchmark\n\nStatus: running {stage}; see JSON for progress.\n",
    )
    report["status"] = "running"
    await asyncio.to_thread(save, output, report)
    roster = profiles()
    try:
        if stage == "decisions":
            report["stages"][stage] = []
            for profile in roster:
                for case in CASES:
                    for source_aware in (False, True):
                        item = await outcomes.one(
                            pipeline, profile, case, roster, framed=False, source_aware=source_aware
                        )
                        report["stages"][stage].append(item)
                        print(
                            f"decision {len(report['stages'][stage])}/100 {profile.agent_id} "
                            f"{case.id} {item['arm']}: "
                            f"{item['action']['action']} ({item['source']})",
                            flush=True,
                        )
                        await asyncio.to_thread(save, output, report)
        elif stage == "framing":
            profile = next(p for p in roster if p.archetype == "influencer")
            report["stages"][stage] = []
            for case in CASES:
                item = await outcomes.one(pipeline, profile, case, roster, framed=True)
                report["stages"][stage].append(item)
                print(
                    f"framing {case.id}: {item['action']['action']} ({item['source']})", flush=True
                )
                await asyncio.to_thread(save, output, report)
        elif stage == "core_plans":
            planned = report.setdefault("core_plans", {})
            for profile in roster:
                if profile.agent_id not in planned:
                    planned[profile.agent_id] = await reflected_core(pipeline, profile)
                    await asyncio.to_thread(save, output, report)
                print(f"core plan {len(planned)}/10 {profile.agent_id}", flush=True)
        elif stage == "reflection":
            report["stages"][stage] = []
            for profile in roster:
                planned = report.setdefault("core_plans", {})
                if profile.agent_id not in planned:
                    planned[profile.agent_id] = await reflected_core(pipeline, profile)
                    await asyncio.to_thread(save, output, report)
                core = planned[profile.agent_id]
                after = await outcomes.one(
                    pipeline, profile, CASES[2], roster, framed=False, core=core["after"]
                )
                repeat = await outcomes.one(
                    pipeline,
                    profile,
                    CASES[2],
                    roster,
                    framed=False,
                    seed=92,
                )
                report["stages"][stage].append(
                    {**core, "sample": after, "unchanged_core_repeat": repeat}
                )
                print(
                    f"reflection {len(report['stages'][stage])}/10 {profile.agent_id} "
                    f"changed={core['changed']} action={after['action']['action']}",
                    flush=True,
                )
                await asyncio.to_thread(save, output, report)
        elif stage == "smoke":
            from tests.evals.persona_benchmark import trait_smoke

            report["stages"][stage] = await trait_smoke(pipeline)
        elif stage in {"calibration", "judge"}:
            from tests.evals.persona_judge import evaluate_judge

            samples = report["stages"]["decisions"] if stage == "judge" else []
            report["stages"][stage] = await evaluate_judge(pipeline, samples)
        elif stage in {"report", "report_partial"}:
            from tests.evals.persona_analysis import analyze, render

            report["analysis"] = analyze(report, allow_pending_smoke=stage == "report_partial")
            await asyncio.to_thread(output.with_suffix(".md").write_text, render(report))
        else:
            raise ValueError(f"unknown stage {stage}")
        report["status"] = (
            "complete"
            if stage == "report"
            else "partial_report"
            if stage == "report_partial"
            else "stage_complete"
        )
    except BaseException as exc:
        report["status"] = "incomplete"
        report["error"] = {"stage": stage, "type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        cost = {
            "mode": mode,
            "availability_outcome_replays": outcomes.replayed,
            "calls": len(ledger.entries),
            "cache_hits": sum(e.cache_hit for e in ledger.entries),
            "tokens": sum(e.total_tokens for e in ledger.entries),
            "billable_tokens": sum(e.billable_tokens for e in ledger.entries),
            "cost_usd": sum(e.cost_usd for e in ledger.entries),
            "ledger": [asdict(e) for e in ledger.entries],
        }
        report["costs"][stage] = cost
        if cost["billable_tokens"]:
            report.setdefault("recording_sessions", []).append({"stage": stage, **cost})
        # UUIDs in trace attribution need a stable JSON representation.
        await asyncio.to_thread(save, output, json.loads(json.dumps(report, default=str)))
        if stage not in {"report", "report_partial"} or report["status"] == "incomplete":
            observed = len(report["stages"].get("decisions", []))
            progress = (
                f"Stopped at {stage}: {report['error']['type']}. "
                if "error" in report
                else f"Last completed stage: {stage}. "
            )
            await asyncio.to_thread(
                output.with_suffix(".md").write_text,
                "# Persona behavior benchmark\n\nStatus: study incomplete.\n\n"
                f"Processed main decision cases: {observed}/100.\n\n"
                + progress
                + "Provider outages are not behavioral wait observations. "
                "Population adherence, clustering, reflection effects and the five-round "
                "trait smoke remain unverified. Resume with `make eval-personas "
                "ARGS='--mode cache_first'` after quota recovers; replay is the default.\n",
            )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode", choices=("live", "cache_first", "replay_only"), default="replay_only"
    )
    parser.add_argument(
        "--stage",
        choices=(
            "decisions",
            "framing",
            "reflection",
            "core_plans",
            "smoke",
            "calibration",
            "judge",
            "report",
            "report_partial",
            "all",
        ),
        default="all",
    )
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--recordings", type=Path, default=RECORDINGS)
    args = parser.parse_args()
    stages = (
        ("decisions", "framing", "reflection", "smoke", "judge", "report")
        if args.stage == "all"
        else (args.stage,)
    )

    async def workflow() -> None:
        limiter = BenchmarkLimiter()
        for stage in stages:
            await run_stage(
                stage,
                mode=args.mode,
                output=args.output,
                recordings=args.recordings,
                limiter=limiter,
            )

    asyncio.run(workflow())


if __name__ == "__main__":
    main()
