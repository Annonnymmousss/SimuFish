"""Frozen regression policy: three percentage points, never automatic rebaselining.

Fresh retrieval and frozen-answer judge diagnostics are deliberately separate.
A replayed sample does not measure fresh generated answers or population accuracy.
"""

from __future__ import annotations

import hashlib
import math
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from app.llm.cache import cache_key
from app.llm.registry import ModelRegistry
from pydantic import Field

from tests.evals.memory_cases import CASES, FixtureModel, load_suite
from tests.evals.memory_judge import (
    DIMENSIONS,
    JudgeVerdict,
    judge_request,
    load_judge_inputs,
    require_different_family,
    select_samples,
)
from tests.evals.memory_judge_controls import control_suite, validate_controls
from tests.evals.memory_metrics import mean_rankings, ranking_score

VARIANTS = ("full", "cosine-only", "no-rerank")
METRICS = ("precision_at_5", "recall_at_10", "ndcg_at_10", "mrr")
BASELINE = CASES.parent / "memory_regression_baseline.json"


class Rate(FixtureModel):
    value: float = Field(ge=0, le=1, allow_inf_nan=False)
    count: int = Field(ge=1)


class Snapshot(FixtureModel):
    version: Literal[1] = 1
    created_at: str
    contract: dict[str, Any]
    ranking: dict[str, dict[str, Rate]]
    dimensions: dict[str, Rate]
    context_medians: dict[str, Annotated[float, Field(ge=0, allow_inf_nan=False)]]


class Baseline(FixtureModel):
    version: Literal[1] = 1
    max_drop: float = Field(default=0.03, ge=0.03, le=0.03, allow_inf_nan=False)
    snapshot: Snapshot
    sources: dict[str, str]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(retrieval: dict[str, Any], judge: dict[str, Any]) -> Snapshot:
    """Recompute scores and bind coverage/inputs before accepting a report."""
    suite = load_suite()
    if (
        retrieval["split"] != "test"
        or set(retrieval["variants"]) != set(VARIANTS)
        or retrieval["fixture_manifest_sha256"] != digest(CASES / "manifest.json")
    ):
        raise ValueError("retrieval dataset/split/variants mismatch")
    if judge["status"] != "validated_sample" or judge["validation_method"] != "controls":
        raise ValueError("complete constructed-control validation and scoring required")
    calibration, sample = select_samples(load_judge_inputs())
    controls = validate_controls(
        control_suite(calibration[0].source_model), judge["calibration"], judge["judge_model"]
    )
    if not controls["passed"] or controls != judge["control_validation"]:
        raise ValueError("invalid constructed-control evidence")
    if len(judge["sample"]) != len(sample):
        raise ValueError("incomplete judge sample")
    bindings = []
    scores: dict[str, list[bool]] = {d: [] for d in DIMENSIONS}
    registry = ModelRegistry()
    for n, (item, result) in enumerate(zip(sample, judge["sample"], strict=True)):
        request, rotation = judge_request(item, n + 60)
        if (
            result["id"] != item.id
            or result["input_sha256"] != item.fingerprint
            or result["judge_model"] != judge["judge_model"]
            or result["request_key"] != cache_key(registry.get(judge["judge_model"]), request)
            or result["dimension"] != item.frozen.case.dimension
            or any(result[k] != v for k, v in rotation.items())
        ):
            raise ValueError("judge sample binding changed or duplicated")
        require_different_family(item.source_model, result["judge_model"])
        JudgeVerdict.model_validate({k: result[k] for k in ("assessment", "verdict")})
        scores[item.frozen.case.dimension].append(result["verdict"] == "correct")
        bindings.append(
            {"id": item.id, "input": item.fingerprint, "request": result["request_key"]}
        )
    dimensions = {}
    for d, own in scores.items():
        actual = statistics.mean(own)
        if judge["dimensions"][d] != {"count": len(own), "accuracy": actual}:
            raise ValueError("judge dimension aggregate mismatch")
        dimensions[d] = Rate(value=actual, count=len(own))
    expected = {p.id: p for p in suite.probes if p.split == "test"}
    rankings = {}
    medians = {}
    ceilings = {}
    for variant, row in retrieval["variants"].items():
        probes = row["probes"]
        if len(probes) != len(expected) or {p["id"] for p in probes} != set(expected):
            raise ValueError("incomplete or duplicated retrieval probes")
        if row["visibility_violations"] or any(
            p["forbidden_hits"] or p["visibility_violations"] for p in probes
        ):
            raise ValueError("retrieval visibility violation")
        calculated = []
        for probe in probes:
            score = ranking_score(probe["ranked"], expected[probe["id"]].relevant)
            if score is not None:
                calculated.append(score)
        mean = mean_rankings(calculated)
        count = len(calculated)
        for key in (*METRICS, "precision_at_5_ceiling"):
            value = mean[key]
            if value is None or not math.isclose(row["ranking"][key], float(value), abs_tol=1e-12):
                raise ValueError("ranking aggregate mismatch")
        if row["ranking"]["count"] != count:
            raise ValueError("ranking count mismatch")
        rankings[variant] = {m: Rate(value=row["ranking"][m], count=count) for m in METRICS}
        medians[variant] = float(row["median_context_tokens_estimate"])
        if not math.isfinite(medians[variant]) or medians[variant] < 0:
            raise ValueError("invalid context estimate")
        ceilings[variant] = row["ranking"]["precision_at_5_ceiling"]
    contract = {
        "fixture_manifest_sha256": retrieval["fixture_manifest_sha256"],
        "split": retrieval["split"],
        "embedding_model": retrieval["embedding_model"],
        "embedding_dimensions": retrieval["embedding_dimensions"],
        "reranker_model": retrieval["reranker_model"],
        "weights": retrieval["weights"],
        "request": retrieval["request"],
        "measurement": retrieval["measurement"],
        "answer_prompt_version": retrieval["answer_prompt_version"],
        "judge_model": judge["judge_model"],
        "judge_prompt_versions": sorted({r["prompt_version"] for r in judge["calibration"]}),
        "oracle_sha256": controls["oracle_sha256"],
        "control_thresholds": controls["thresholds"],
        "sample": bindings,
        "precision_at_5_ceilings": ceilings,
    }
    return Snapshot(
        created_at=datetime.now(UTC).isoformat(),
        contract=contract,
        ranking=rankings,
        dimensions=dimensions,
        context_medians=medians,
    )


def compare(current: Snapshot, baseline: Baseline) -> list[str]:
    """Exactly three points is allowed; larger drops, coverage drift and NaNs fail."""
    previous = baseline.snapshot
    if current.contract != previous.contract:
        raise ValueError("benchmark contract changed; review an explicit baseline update")
    if set(current.ranking) != set(VARIANTS) or set(current.dimensions) != set(DIMENSIONS):
        raise ValueError("incomplete current metrics")
    if set(previous.ranking) != set(VARIANTS) or set(previous.dimensions) != set(DIMENSIONS):
        raise ValueError("incomplete baseline metrics")
    failures = []
    pairs: list[tuple[str, Rate, Rate]] = []
    for v in VARIANTS:
        if set(current.ranking[v]) != set(METRICS) or set(previous.ranking[v]) != set(METRICS):
            raise ValueError("incomplete ranking metrics")
        pairs.extend((f"{v}.{m}", current.ranking[v][m], previous.ranking[v][m]) for m in METRICS)
    pairs.extend(
        (f"sampled_semantic.{d}", current.dimensions[d], previous.dimensions[d]) for d in DIMENSIONS
    )
    for name, now, old in pairs:
        if now.count != old.count:
            failures.append(f"{name}: coverage changed {old.count} -> {now.count}")
        if old.value - now.value > baseline.max_drop + 1e-12:
            failures.append(
                f"{name}: {old.value:.6f} -> {now.value:.6f}, drop >3 percentage points"
            )
    if set(current.context_medians) != set(VARIANTS):
        raise ValueError("missing context measurements")
    for v, value in current.context_medians.items():
        if not math.isfinite(value) or not 0 <= value <= 900:
            failures.append(f"{v}: invalid or >900 median context tokens")
    return failures


def load_baseline(path: Path = BASELINE) -> Baseline:
    return Baseline.model_validate_json(path.read_text())
