"""Robustness reports distinguish measured counterexamples from missing coverage."""

from __future__ import annotations

import hashlib
import json
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.domain.audit import AuditClaim, AuditVariant, audit_matrix
from app.domain.broadcast import Value
from app.domain.experiments import VALIDITY_CAVEAT, repeat_seeds
from app.domain.halting import HaltingConfig
from app.domain.provenance import RunConfig
from app.domain.referee import RefereeConfig
from app.domain.run_control import RunOptions


class AuditPlan(Value):
    run: RefereeConfig
    control: RunOptions = Field(default_factory=RunOptions)
    treatment: RunOptions
    declared_paths: tuple[str, ...]
    halting: HaltingConfig = Field(
        default_factory=lambda: HaltingConfig(max_rounds=6, convergence=False)
    )
    repeats: int = Field(default=3, ge=3, le=10, strict=True)
    claims: tuple[AuditClaim, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_claims(self) -> AuditPlan:
        if len({c.name for c in self.claims}) != len(self.claims):
            raise ValueError("audit claim names must be unique")
        if self.control.persona_controls != self.treatment.persona_controls:
            raise ValueError("nuisance controls cannot be the declared intervention")
        return self

    @property
    def plan_hash(self) -> str:
        return hashlib.sha256(
            json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


class AuditRefs(Value):
    variant: AuditVariant
    control: UUID
    calibration: UUID
    holdout: UUID
    treatment: UUID

    @model_validator(mode="after")
    def _independent_groups(self) -> AuditRefs:
        if len({self.control, self.calibration, self.holdout, self.treatment}) != 4:
            raise ValueError("audit requires four distinct repeat groups")
        return self


class AuditObservation(Value):
    claim: str
    seed: int
    run_id: UUID
    observed: str | int | None
    supports: bool
    event_id: str | None = None


class AuditCase(Value):
    refs: AuditRefs
    qualified: bool
    issues: tuple[str, ...] = ()
    divergence_round: int | None = None
    observations: tuple[AuditObservation, ...] = ()
    config_hashes: tuple[str, ...] = ()
    condition_hashes: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    execution_modes: tuple[str, ...] = ()


class AuditFinding(Value):
    claim: str
    label: Literal["robust", "artifact", "inconclusive"]
    explanation: str
    counterexamples: tuple[AuditObservation, ...] = ()


class RobustnessReport(Value):
    scope: Literal["scripted_controls", "live", "recorded_runs"]
    plan_hash: str
    plan: AuditPlan
    reference_config: RunConfig | None = None
    complete: bool
    cases: tuple[AuditCase, ...]
    findings: tuple[AuditFinding, ...]
    caveat: str = (
        VALIDITY_CAVEAT + " Labels apply only to the declared backend, scenarios and tested matrix."
    )


def classify(plan: AuditPlan, cases: tuple[AuditCase, ...], *, scope: str) -> RobustnessReport:
    required = {v.name for v in audit_matrix()}
    names = [case.refs.variant.name for case in cases]
    if len(names) != len(set(names)) or set(names) - required:
        raise ValueError("audit cases must be unique members of the declared matrix")
    matrix = {v.name: v for v in audit_matrix()}
    if any(matrix[c.refs.variant.name] != c.refs.variant for c in cases):
        raise ValueError("audit case does not match its declared matrix setting")
    seeds = set(repeat_seeds(plan.run.seed, plan.repeats))

    def coverage(case: AuditCase, name: str) -> bool:
        values = [o for o in case.observations if o.claim == name]
        return len(values) == plan.repeats and {o.seed for o in values} == seeds

    baseline = next((c for c in cases if c.refs.variant.name == "baseline"), None)
    complete = set(names) == required and all(case.qualified for case in cases)
    findings = []
    for claim in plan.claims:
        supported = (
            baseline is not None
            and baseline.qualified
            and coverage(baseline, claim.name)
            and all(o.supports for o in baseline.observations if o.claim == claim.name)
        )
        counterexamples = tuple(
            o
            for c in cases
            if c.qualified and c.refs.variant.name != "baseline"
            for o in c.observations
            if o.claim == claim.name and o.seed in seeds and not o.supports
        )
        covered = all(coverage(c, claim.name) for c in cases)
        if supported and counterexamples:
            label = "artifact"
            explanation = (
                "Supported in baseline, but measured counterexamples "
                "appear after a nuisance change."
            )
        elif (
            supported
            and complete
            and covered
            and all(o.supports for c in cases for o in c.observations if o.claim == claim.name)
        ):
            label = "robust"
            explanation = (
                "Supported by every seed under every required one-factor setting, "
                "within this report's scope."
            )
        else:
            label = "inconclusive"
            explanation = (
                "Baseline support, clean calibration or complete matrix coverage is missing."
            )
        findings.append(
            AuditFinding(
                claim=claim.name,
                label=label,
                explanation=explanation,
                counterexamples=counterexamples,
            )
        )
    return RobustnessReport(
        scope=scope,
        plan_hash=plan.plan_hash,
        plan=plan,
        complete=complete,
        cases=cases,
        findings=tuple(findings),
    )


def render_markdown(report: RobustnessReport) -> str:
    lines = [
        "# Robustness audit",
        "",
        f"Backend scope: **{report.scope}**. Complete matrix: **{report.complete}**.",
        "",
        report.caveat,
        "",
    ]
    if report.scope == "scripted_controls":
        lines += [
            "This is a scripted mechanism audit, not evidence of real-model robustness. "
            "Model decisions are controlled; nuisance settings and run machinery are exercised.",
            "",
        ]
    lines += [
        f"Plan hash: `{report.plan_hash}`",
        "",
        "| Conclusion | Label | Evidence |",
        "| --- | --- | --- |",
    ]

    def safe(value: str) -> str:
        return value.replace("|", "\\|").replace("\n", " ")

    for finding in report.findings:
        lines.append(
            f"| {safe(finding.claim)} | **{finding.label}** | {safe(finding.explanation)} |"
        )
    for finding in report.findings:
        for example in finding.counterexamples:
            lines.append(
                f"\nCounterexample: seed `{example.seed}`, run `{example.run_id}`, "
                f"observed `{example.observed}`, event `{example.event_id}`."
            )
    lines += [
        "",
        "| Setting | Qualified | Divergence round | Issues |",
        "| --- | --- | --- | --- |",
    ]
    for case in report.cases:
        lines.append(
            f"| {case.refs.variant.name} | {case.qualified} | {case.divergence_round} | "
            f"{safe('; '.join(case.issues))} |"
        )
    return "\n".join(lines) + "\n"
