"""Qualify an independent calibration, detect differences and attach actual receipts."""

from uuid import UUID

from app.core.errors import ConflictError
from app.domain.divergence import DivergenceReport, RoundEvidence, detect_divergence
from app.domain.experiments import RepeatGroup
from app.services.repeats import RepeatService
from app.services.runs import RunService


class DivergenceService:
    def __init__(self, runs: RunService) -> None:
        self.runs = runs
        self.repeats = RepeatService(runs)

    async def report(self, group_id: UUID, baseline_group_id: UUID) -> DivergenceReport:
        if group_id == baseline_group_id:
            raise ConflictError(
                "Calibration must use a separate A-vs-A condition, not the target itself."
            )
        group, baseline = (
            await self.repeats.get(group_id),
            await self.repeats.get(baseline_group_id),
        )
        if group.paired_with is None or baseline.kind != "baseline":
            raise ConflictError("A paired target and an A-vs-A calibration group are required.")
        if baseline.paired_with != group.paired_with:
            raise ConflictError("Calibration and target must share the same control repeat group.")
        target, calibration = (
            await self.repeats.results(group.id),
            await self.repeats.results(baseline.id),
        )
        if not target.comparison_ready or not calibration.comparison_ready:
            raise ConflictError(
                "Divergence requires complete, clean, matched repeat groups.",
                details={
                    "target_issues": list(target.issues),
                    "calibration_issues": list(calibration.issues),
                },
            )
        parent = await self.repeats.get(group.paired_with)
        control = await self.repeats.results(parent.id)
        try:
            detection = detect_divergence(
                control.series, target.paired_deltas, calibration.paired_deltas
            )
        except ValueError as error:
            raise ConflictError(str(error)) from error
        evidence = []
        if detection.first_round is not None:
            selected = {detection.first_round, detection.confirmed_round}
            for label, condition in (("control", parent), ("treatment", group)):
                reports = await self.repeats._reports(condition)
                for member, report in zip(condition.members, reports, strict=True):
                    for receipt in report.trace:
                        result = receipt.snapshot.result
                        if result.round_number in selected:
                            evidence.append(
                                RoundEvidence(
                                    condition=label,
                                    run_id=member.run_id,
                                    seed=member.seed,
                                    round_number=result.round_number,
                                    events=result.events,
                                    actions=result.resolutions,
                                )
                            )
        interpretation = "within_observed_noise"
        if detection.first_round is not None:
            interpretation = (
                "baseline_instability" if group.kind == "baseline" else "intervention_divergence"
            )
        return DivergenceReport(
            group_id=group.id,
            control_group_id=parent.id,
            baseline_group_id=baseline.id,
            interpretation=interpretation,
            detection=detection,
            evidence=tuple(evidence),
            config_hashes={
                "control": self._hashes(parent),
                "treatment": self._hashes(group),
                "calibration": self._hashes(baseline),
            },
            execution_modes=tuple(
                sorted(set(target.execution_modes) | set(calibration.execution_modes))
            ),
        )

    @staticmethod
    def _hashes(group: RepeatGroup) -> tuple[str, ...]:
        return tuple(member.config_hash for member in group.members)
