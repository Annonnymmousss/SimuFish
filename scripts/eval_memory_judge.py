"""Validate the memory judge with constructed controls, then score a disjoint sample.

make eval-memory-judge ARGS="--mode live"        # records validation and sampled scores
make eval-memory-judge                          # offline replay, gate enforced

Default validation requires balanced constructed controls and position stability.
Optional --validation human retains the independent human kappa gate. Responses
and costs are retained for diagnosis; there is no fallback 'incorrect' judgement.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import statistics
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

import yaml
from app.agents.middleware import LLMPipeline
from app.core.config import LLMMode, Settings
from app.llm.cache import FileCacheStore
from app.llm.ledger import InMemoryLedger
from app.llm.pool import ProviderPool
from app.llm.registry import Provider
from app.llm.router import ModelRouter
from tests.evals.memory_judge import (
    DIMENSIONS,
    HumanLabels,
    InsufficientAgreement,
    calibration_gate,
    judge_one,
    load_judge_inputs,
    require_different_family,
    select_samples,
)
from tests.evals.memory_judge_controls import control_suite, validate_controls

LABELS = Path("tests/evals/cases/memory_judge_human_labels.yaml")
RECORDINGS = Path("tests/evals/fixtures/memory_judge")
OUTPUT = Path("docs/results/memory-judge-validation.json")


def render_report(report: dict[str, Any]) -> str:
    controls = report.get("control_validation")
    if report.get("validation_method") == "controls":
        validation_text = (
            f"Constructed controls: accuracy {controls['accuracy']:.3f}; "
            f"position consistency {controls['position_consistency']:.3f}; "
            f"gate {'passed' if controls['passed'] else 'failed'}. "
            if controls
            else "Constructed-control validation pending. "
        ) + "This is not human agreement or proof of real-world semantic validity."
    else:
        validation_text = f"Optional human κ: {report['kappa']}; require ≥0.6."
    lines = [
        "# Memory judge validation",
        "",
        f"Status: **{report['status']}**; judge `{report['judge_model']}`.",
        "",
        "Scoring uses ten held-out questions, two per dimension; no question group overlaps "
        "calibration, including other retriever variants. Sample rates are not "
        "population accuracy estimates.",
        "",
        validation_text,
        "",
        report.get("reason")
        or (
            "Selected validation gate passed."
            if report["status"] in ("validated_sample", "calibrated_sample")
            else "Validation or scoring incomplete; scores unavailable."
        ),
        "",
        "| dimension | sampled n | judge-rated sample accuracy |",
        "|---|---|---|",
    ]
    for dim in DIMENSIONS:
        data = report["dimensions"][dim]
        score = "n/a" if data["accuracy"] is None else f"{data['accuracy']:.3f}"
        lines.append(f"| {dim} | {data['count']} | {score} |")
    lines += [
        "",
        "| stage | calls | cache hits | response tokens | list-price estimate USD |",
        "|---|---|---|---|---|",
    ]
    for stage, cost in report["costs"].items():
        lines.append(
            f"| {stage} | {cost['calls']} | {cost['cache_hits']} | "
            f"{cost['tokens']} | {cost['cost_usd']:.6f} |"
        )
    lines += [
        "",
        "Costs above are judge-only; answer generation and retrieval remain in "
        "the memory-eval report. Replays have zero billable token cost. "
        "Verdicts use a brief evidence assessment before the score, independently "
        "rotated card/verdict positions and a different actual model family.",
        "",
    ]
    return "\n".join(lines)


def cost_summary(entries: list[Any]) -> dict[str, Any]:
    return {
        "calls": len(entries),
        "cache_hits": sum(e.cache_hit for e in entries),
        "tokens": sum(e.total_tokens for e in entries),
        "billable_tokens": sum(e.billable_tokens for e in entries),
        "cost_usd": sum(e.cost_usd for e in entries),
    }


async def run(
    settings: Settings,
    *,
    mode: LLMMode = "replay_only",
    provider: Provider = "groq",
    validation: Literal["controls", "human"] = "controls",
    labels_path: Path = LABELS,
    recordings: Path = RECORDINGS,
    output: Path = OUTPUT,
) -> dict[str, Any]:
    ledger = InMemoryLedger()
    report: dict[str, Any] = {
        "schema_version": 2,
        "validation_method": validation,
        "control_validation": None,
        "status": "not_calibrated",
        "judge_model": "not_resolved",
        "mode": mode,
        "kappa": None,
        "reason": None,
        "calibration": [],
        "sample": [],
        "dimensions": {d: {"count": 0, "accuracy": None} for d in DIMENSIONS},
        "costs": {"calibration": cost_summary([]), "sample": cost_summary([])},
        "judge_ledger": [],
    }
    # Invalidate an older score report before a failing new run; do not leave a
    # stale passed score looking like the latest calibration outcome.
    output.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(write_report, output, report)
    split_at: int | None = None
    try:
        calibration, sample = select_samples(load_judge_inputs())
        settings = settings.model_copy(
            update={
                "llm_mode": mode,
                "llm_provider_override": provider,
                "llm_failover": False,
            }
        )
        pool = ProviderPool(settings)
        judge_model = pool.registry.resolve("judge", override=provider).name
        report["judge_model"] = judge_model
        for item in (*calibration, *sample):
            require_different_family(item.source_model, judge_model)
        pipeline = LLMPipeline(
            ModelRouter(
                settings,
                pool,
                cache_store=FileCacheStore(recordings),
                ledger=ledger,
            )
        )
        if validation == "controls":
            controls = control_suite(calibration[0].source_model)
            for n, control in enumerate(controls):
                for position in range(2):
                    ordinal = n * 2 + position
                    print(f"control {ordinal + 1}/60: {control.item.id}", flush=True)
                    report["calibration"].append(
                        await judge_one(pipeline, control.item, ordinal, judge_model)
                    )
            split_at = len(ledger.entries)
            report["control_validation"] = validate_controls(
                controls, report["calibration"], judge_model
            )
            if not report["control_validation"]["passed"]:
                report.update(
                    status="scores_refused", reason="Constructed-control validation failed"
                )
                return report
        else:
            for n, item in enumerate(calibration):
                print(f"calibration {n + 1}/30: {item.id}", flush=True)
                report["calibration"].append(await judge_one(pipeline, item, n, judge_model))
            split_at = len(ledger.entries)
            label_bytes = await asyncio.to_thread(labels_path.read_bytes)
            labels = HumanLabels.model_validate(yaml.safe_load(label_bytes))
            report["human_review"] = {
                "status": labels.status,
                "reviewer": labels.reviewer,
                "labels_sha256": hashlib.sha256(label_bytes).hexdigest(),
            }

            try:
                report["kappa"] = calibration_gate(
                    labels, calibration, report["calibration"], judge_model
                )
            except ValueError as exc:
                if isinstance(exc, InsufficientAgreement):
                    report["kappa"] = exc.kappa
                report["status"] = "scores_refused"
                report["reason"] = str(exc)
                return report
        for n, item in enumerate(sample):
            print(f"sample {n + 1}/10: {item.id}", flush=True)
            result = await judge_one(
                pipeline, item, n + (60 if validation == "controls" else 30), judge_model
            )
            report["sample"].append({**result, "dimension": item.frozen.case.dimension})
        for dim in DIMENSIONS:
            own = [r for r in report["sample"] if r["dimension"] == dim]
            report["dimensions"][dim] = {
                "count": len(own),
                "accuracy": statistics.mean(r["verdict"] == "correct" for r in own),
            }
        report["status"] = "validated_sample" if validation == "controls" else "calibrated_sample"
        return report
    except Exception as exc:
        report.update(status="scores_refused", kappa=None, reason=f"{type(exc).__name__}: {exc}")
        report["dimensions"] = {d: {"count": 0, "accuracy": None} for d in DIMENSIONS}
        raise
    finally:
        if split_at is None:
            split_at = len(ledger.entries)
        report["costs"] = {
            "calibration": cost_summary(ledger.entries[:split_at]),
            "sample": cost_summary(ledger.entries[split_at:]),
        }
        report["judge_ledger"] = [asdict(e) for e in ledger.entries]
        await asyncio.to_thread(write_report, output, report)


def write_report(output: Path, report: dict[str, Any]) -> None:
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    output.with_suffix(".md").write_text(render_report(report))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode", choices=("replay_only", "cache_first", "live"), default="replay_only"
    )
    parser.add_argument("--provider", choices=("groq", "google", "ollama"), default="groq")
    parser.add_argument("--validation", choices=("controls", "human"), default="controls")
    parser.add_argument("--labels", type=Path, default=LABELS)
    parser.add_argument("--recordings", type=Path, default=RECORDINGS)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    report = asyncio.run(
        run(
            Settings(),
            mode=args.mode,
            provider=args.provider,
            validation=args.validation,
            labels_path=args.labels,
            recordings=args.recordings,
            output=args.output,
        )
    )
    print(render_report(report))
    if report["status"] not in ("validated_sample", "calibrated_sample"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
