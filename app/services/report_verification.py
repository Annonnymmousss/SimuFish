"""Verify authoritative receipts, apply Critic policy, and store the complete audit."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from app.agents.critic import critique
from app.agents.structured import StructuredCaller
from app.core.errors import ConflictError, NotFoundError
from app.domain.reports import (
    AnalystReport,
    CitationEvidence,
    ClaimReview,
    EventReference,
    ReportSection,
)
from app.domain.verification import citation_errors
from app.infra.repositories.reports import ReportRepository
from app.llm.budget import call_context
from app.llm.errors import CacheMissError, LLMError
from app.llm.registry import ModelRegistry
from app.services.divergence import DivergenceService
from app.services.repeats import RepeatService
from app.services.runs import RunService


class ReportVerificationService:
    def __init__(
        self,
        runs: RunService,
        caller: StructuredCaller | None = None,
        *,
        registry: ModelRegistry | None = None,
    ) -> None:
        self.runs, self.caller = runs, caller or runs.pipeline
        self.registry = registry or ModelRegistry()

    async def verify(
        self, draft: AnalystReport, *, comparison: tuple[UUID, UUID] | None = None
    ) -> AnalystReport:
        if draft.verification_status != "unverified":
            raise ConflictError("Verify the original draft, not an already filtered report.")
        primary = draft.run_ids[0]
        root = await self.runs.report(primary)
        if draft.as_of_round > root.final_state.round_number:
            raise ConflictError("Report horizon is outside committed observations.")
        conditions: dict[UUID, str | None] = {primary: None}
        if comparison is not None:
            await DivergenceService(self.runs).report(*comparison)
            repeats = RepeatService(self.runs)
            treatment = await repeats.get(comparison[0])
            assert treatment.paired_with is not None
            control = await repeats.get(treatment.paired_with)
            conditions = {
                member.run_id: label
                for label, group in (("control", control), ("treatment", treatment))
                for member in group.members
            }
            if primary not in conditions:
                raise ConflictError("Comparison does not include the report run.")
        observations = {}
        roster: set[str] = set()
        for run_id, condition in conditions.items():
            run = root if run_id == primary else await self.runs.report(run_id)
            roster.update(run.run.world.agent_ids)
            for receipt in run.trace:
                for event in receipt.snapshot.result.events:
                    observations[(run_id, event.id)] = CitationEvidence(
                        run_id=run_id, event_id=event.id, event=event, condition=condition
                    )
        reviews = []
        incomplete = any(section.status != "draft" for section in draft.sections)
        for section in draft.sections:
            for index, claim in enumerate(section.claims):
                evidence = tuple(
                    observations[(ref.run_id, ref.event_id)]
                    for ref in draft.citation_sources
                    if ref.event_id in claim.citations
                    and (ref.run_id, ref.event_id) in observations
                )
                errors = citation_errors(
                    claim,
                    evidence,
                    as_of_round=draft.as_of_round,
                    roster=roster,
                    counterfactual=section.name == "counterfactual",
                )
                if set(draft.run_ids) - conditions.keys():
                    errors += ("report_run_outside_comparison_scope",)
                for citation in claim.citations:
                    refs = [ref for ref in draft.citation_sources if ref.event_id == citation]
                    if len(refs) != 1 or any(
                        (ref.run_id, ref.event_id) not in observations for ref in refs
                    ):
                        errors += (f"invalid_citation_source:{citation}",)
                verdict, disposition = "unsupported", "dropped"
                reason = "; ".join(errors)[:1000]
                model = family = version = None
                if not errors:
                    try:
                        if not section.generator_models:
                            raise ConflictError("Missing actual generator model provenance.")
                        families = tuple(
                            sorted(
                                {
                                    self.registry.get(name).family
                                    for name in section.generator_models
                                }
                            )
                        )
                        with call_context(run_id=primary, round=claim.round):
                            judgment, model, family, version = await critique(
                                self.caller,
                                claim,
                                evidence,
                                excluded_families=families,
                                registry=self.registry,
                            )
                        verdict, reason = judgment.verdict, judgment.reason
                        disposition = {"supported": "kept", "partially": "demoted"}.get(
                            verdict, "dropped"
                        )
                    except CacheMissError:
                        raise
                    except (LLMError, ConflictError) as error:
                        verdict = "unreviewed"
                        reason = (
                            "Actual generator model provenance is missing; "
                            "independent review is unavailable."
                            if not section.generator_models
                            else f"Independent Critic unavailable: {error.code}"
                        )
                        incomplete = True
                reviews.append(
                    ClaimReview.model_validate(
                        {
                            "section": section.name,
                            "index": index,
                            "original": claim,
                            "verdict": verdict,
                            "disposition": disposition,
                            "reason": reason,
                            "errors": errors,
                            "evidence": evidence,
                            "critic_model": model,
                            "critic_family": family,
                            "prompt_version": version,
                        }
                    )
                )
        sections = []
        for section in draft.sections:
            kept = tuple(
                review.original.model_copy(update={"kind": "speculation"})
                if review.disposition == "demoted"
                else review.original
                for review in reviews
                if review.section == section.name and review.disposition != "dropped"
            )
            dropped = len(section.claims) - len(kept)
            abstention = section.abstention
            if dropped:
                abstention = (f"{dropped} claim(s) omitted by verification. " + abstention)[
                    :1000
                ].strip()
            sections.append(
                ReportSection.model_validate(
                    {
                        **section.model_dump(),
                        "claims": kept,
                        "abstention": abstention,
                    }
                )
            )
        retained_sources = {
            (item.run_id, item.event_id): EventReference(run_id=item.run_id, event_id=item.event_id)
            for review in reviews
            if review.disposition != "dropped"
            for item in review.evidence
        }
        status = "incomplete" if incomplete else "complete" if reviews else "empty"
        data = draft.model_dump()
        data.update(
            id=uuid4(),
            created_at=datetime.now(UTC),
            sections=sections,
            reviews=reviews,
            run_ids=tuple(dict.fromkeys([primary, *(key[0] for key in retained_sources)])),
            citation_sources=tuple(retained_sources.values()),
            verification_status=status,
            verified=status == "complete",
            groundedness_score=(
                sum(r.verdict == "supported" for r in reviews) / len(reviews)
                if status == "complete"
                else None
            ),
        )
        result = AnalystReport.model_validate(data)
        async with self.runs.db.session() as session:
            await ReportRepository(session, primary).add(draft, result)
            await session.commit()
        return result

    async def get(self, run_id: UUID, report_id: UUID) -> AnalystReport:
        async with self.runs.db.session() as session:
            report = await ReportRepository(session, run_id).get(report_id)
        if report is None:
            raise NotFoundError("Stored report not found in this run.")
        return report
