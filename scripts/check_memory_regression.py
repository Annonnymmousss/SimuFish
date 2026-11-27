"""Fresh retrieval + frozen semantic replay, compared with a reviewed baseline.

make eval-memory-ci                           # no provider calls, no baseline writes
make eval-memory-full                         # also append local trend history
Initial baseline creation is explicit and refuses to replace an existing file.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

from app.core.config import Settings
from tests.evals.memory_regression import (
    BASELINE,
    Baseline,
    compare,
    digest,
    load_baseline,
    snapshot,
)

from scripts import eval_memory, eval_memory_judge
from scripts.memory_trends import append_history

OUTPUT = Path("docs/results/memory-regression-latest")


def write_result(directory: Path, result: dict[str, Any]) -> None:
    (directory / "gate.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    lines = [
        "# Memory regression gate",
        "",
        f"Status: **{result['status']}**.",
        "",
        "Drops greater than three percentage points fail. Fresh retrieval is measured "
        "separately from frozen-answer sampled semantic diagnostics. No provider calls.",
        "",
    ]
    lines += [f"- {message}" for message in result["failures"]]
    if result.get("snapshot"):
        lines += ["", "| variant | P@5 | Recall@10 | nDCG@10 | MRR@10 |", "|---|---|---|---|---|"]
        for v, rates in result["snapshot"]["ranking"].items():
            values = " | ".join(
                f"{rates[m]['value']:.6f}"
                for m in ("precision_at_5", "recall_at_10", "ndcg_at_10", "mrr")
            )
            lines.append(f"| {v} | {values} |")
        lines += ["", "| frozen answer dimension | n | sampled judge accuracy |", "|---|---|---|"]
        for d, r in result["snapshot"]["dimensions"].items():
            lines.append(f"| {d} | {r['count']} | {r['value']:.3f} |")
    (directory / "gate.md").write_text("\n".join(lines) + "\n")


async def run(
    settings: Settings,
    *,
    baseline_path: Path = BASELINE,
    output: Path = OUTPUT,
    history: Path | None = None,
    write_baseline: bool = False,
) -> dict[str, Any]:
    await asyncio.to_thread(output.mkdir, parents=True, exist_ok=True)
    result: dict[str, Any] = {
        "version": 1,
        "status": "incomplete",
        "passed": False,
        "failures": ["Evaluation incomplete"],
        "snapshot": None,
    }
    await asyncio.to_thread(write_result, output, result)
    try:
        if write_baseline:
            if os.environ.get("CI") or settings.app_env == "ci":
                raise ValueError("baseline writes are forbidden in CI")
            if await asyncio.to_thread(baseline_path.exists):
                raise FileExistsError("refusing to replace an existing baseline")
            baseline = None
        else:
            # Missing or invalid baseline must fail before expensive measurements.
            baseline = await asyncio.to_thread(load_baseline, baseline_path)
        retrieval = await eval_memory.run(
            settings,
            split="test",
            answer_mode="off",
            output=output / "retrieval.json",
            recordings=eval_memory_judge.RECORDINGS.parent / "memory_answers",
        )
        judge = await eval_memory_judge.run(
            settings, mode="replay_only", output=output / "judge.json"
        )
        current = snapshot(retrieval, judge)
        if baseline is None:
            baseline = Baseline(
                snapshot=current,
                sources={
                    "retrieval_report_sha256": digest(output / "retrieval.json"),
                    "judge_report_sha256": digest(output / "judge.json"),
                },
            )
            initial_failures = compare(current, baseline)
            if initial_failures:
                raise ValueError(
                    "cannot freeze invalid initial baseline: " + "; ".join(initial_failures)
                )
            # Exclusive create: concurrent runs cannot overwrite reviewed data.
            baseline_path.parent.mkdir(parents=True, exist_ok=True)
            with baseline_path.open("x") as handle:
                handle.write(baseline.model_dump_json(indent=2) + "\n")
        failures = compare(current, baseline)
        result.update(
            status="failed" if failures else "passed",
            passed=not failures,
            failures=failures,
            snapshot=current.model_dump(mode="json"),
            baseline_sha256=await asyncio.to_thread(digest, baseline_path),
        )
        if history is not None:
            await asyncio.to_thread(append_history, history, current, not failures)
    except Exception as exc:
        result.update(status="failed", passed=False, failures=[f"{type(exc).__name__}: {exc}"])
    finally:
        await asyncio.to_thread(write_result, output, result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--history", type=Path)
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args()
    result = asyncio.run(
        run(
            Settings(),
            baseline_path=args.baseline,
            output=args.output,
            history=args.history,
            write_baseline=args.write_baseline,
        )
    )
    print(json.dumps({"status": result["status"], "failures": result["failures"]}, indent=2))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
