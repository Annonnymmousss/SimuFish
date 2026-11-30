"""Paired one-lever response curves with explicit sample and evidence coverage."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.domain.audit import WeightName
from app.domain.broadcast import Value
from app.domain.experiments import VALIDITY_CAVEAT, Summary
from app.domain.halting import HaltingConfig
from app.domain.provenance import RunConfig
from app.domain.referee import RefereeConfig
from app.domain.run_control import RunOptions
from app.domain.scheduling import SchedulerConfig


class SweepPlan(Value):
    name: str = Field(min_length=1, max_length=200)
    run: RefereeConfig
    options: RunOptions = Field(default_factory=RunOptions)
    scheduler: SchedulerConfig | None = None
    halting: HaltingConfig = Field(
        default_factory=lambda: HaltingConfig(max_rounds=4, convergence=False)
    )
    lever: Literal["price", "retrieval"]
    entity: str = "Product"
    weight: WeightName = "relevance"
    values: tuple[Decimal, ...] = Field(min_length=4, max_length=4)
    repeats: int = Field(default=2, ge=2, le=10, strict=True)
    metrics: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _consistent(self) -> SweepPlan:
        if any(not v.is_finite() or v <= 0 for v in self.values):
            raise ValueError("sweep values must be finite and positive")
        if len(set(self.values)) != 4 or tuple(sorted(self.values)) != self.values:
            raise ValueError("sweep requires four unique increasing values")
        if self.lever == "price" and self.entity not in self.run.prices:
            raise ValueError("price sweep must name an initially priced entity")
        if self.lever == "retrieval" and any(
            not Decimal("0.8") <= v <= Decimal("1.2") for v in self.values
        ):
            raise ValueError("retrieval factors must remain within 0.8..1.2")
        if self.baseline not in self.values:
            raise ValueError("sweep must contain the declared configuration's baseline value")
        if len(set(self.metrics)) != len(self.metrics) or any(not m.strip() for m in self.metrics):
            raise ValueError("metric names must be nonempty and unique")
        if self.scheduler is not None and self.scheduler.seed != self.run.seed:
            raise ValueError("scheduler seed must match the run seed")
        if self.halting.convergence:
            raise ValueError("response curves require a fixed horizon; disable convergence")
        if self.lever == "price" and any(
            v > Decimal("1000000000000") or v != v.quantize(Decimal("0.01")) for v in self.values
        ):
            raise ValueError("price values must fit the money bound and whole cents")
        # Validate all concrete values now, before allocating groups.
        for value in self.values:
            self.condition(value)
        return self

    @property
    def baseline(self) -> Decimal:
        if self.lever == "price":
            return self.run.prices[self.entity]
        return Decimal(str(self.options.persona_controls.retrieval_factors.get(self.weight, 1.0)))

    @property
    def plan_hash(self) -> str:
        data = self.model_dump(mode="json")
        # Decimal spelling must not turn 10 and 10.0 into different plans.
        data["values"] = [str(v.normalize()) for v in self.values]
        return hashlib.sha256(
            json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def condition(self, value: Decimal) -> tuple[RefereeConfig, RunOptions]:
        run, options = self.run.model_dump(), self.options.model_dump()
        if self.lever == "price":
            run["prices"][self.entity] = value.quantize(Decimal("0.01"))
        else:
            options["persona_controls"]["retrieval_factors"][self.weight] = float(value)
        return RefereeConfig.model_validate(run), RunOptions.model_validate(options)


class SweepRefs(Value):
    plan_hash: str
    groups: tuple[UUID, ...] = Field(min_length=4, max_length=4)

    @model_validator(mode="after")
    def _distinct(self) -> SweepRefs:
        if len(set(self.groups)) != 4:
            raise ValueError("each sweep point requires a separate group")
        return self


class SweepWitness(Value):
    round_number: int
    actor: str
    action: str
    accepted: bool
    event_id: str | None
    evidence_ids: tuple[str, ...] = ()
    reason: str


class SweepSample(Value):
    run_id: UUID
    seed: int
    config_hash: str
    status: str
    reached_round: int
    values: dict[str, Decimal]
    witnesses: tuple[SweepWitness, ...] = ()


class SweepPoint(Value):
    value: Decimal
    group_id: UUID
    qualified: bool
    issues: tuple[str, ...]
    samples: tuple[SweepSample, ...]
    summary: dict[str, Summary] = Field(default_factory=dict)
    paired_delta: dict[str, Summary] = Field(default_factory=dict)


class SweepReport(Value):
    scope: Literal["scripted_controls", "live"]
    plan: SweepPlan
    refs: SweepRefs
    reference_config: RunConfig
    complete: bool
    points: tuple[SweepPoint, ...]
    execution_modes: tuple[str, ...]
    caveat: str = (
        VALIDITY_CAVEAT + " A response curve is descriptive, not a calibrated significance test. "
        "Cache replays do not measure fresh provider variability."
    )


def render_sweep(report: SweepReport) -> str:
    def safe(value: str) -> str:
        return value.replace("|", "\\|").replace("\n", " ")

    lines = [
        f"## {safe(report.plan.name)}",
        "",
        f"Scope: **{report.scope}**; complete: **{report.complete}**.",
        "",
        report.caveat,
        "",
        f"Lever: `{report.plan.lever}`; baseline: `{report.plan.baseline}`; "
        f"{report.plan.repeats} paired repeats x {report.plan.halting.max_rounds} rounds.",
        "",
        "| Value | Metric | Samples | Mean | Min-max | Sample SD | Paired Δ from baseline |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for point in report.points:
        for metric in report.plan.metrics:
            summary = point.summary.get(metric)
            delta = point.paired_delta.get(metric)
            if summary is None:
                cells = (
                    f"0/{report.plan.repeats} | unavailable | unavailable | "
                    "unavailable | unavailable"
                )
            else:
                cells = (
                    f"{summary.samples}/{summary.expected} | {summary.mean} | "
                    f"{summary.minimum}-{summary.maximum} | {summary.sample_stddev} | "
                    f"{delta.mean if delta else 'unavailable'}"
                )
            lines.append(f"| {point.value} | {safe(metric)} | {cells} |")
    for point in report.points:
        if point.issues:
            lines += ["", f"Value {point.value}: {safe('; '.join(point.issues))}"]
    return "\n".join(lines) + "\n"
