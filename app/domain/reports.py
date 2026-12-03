"""Versioned report shape; citation syntax is not a verdict of semantic support."""

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.events import Event
from app.domain.experiments import VALIDITY_CAVEAT

SectionName = Literal[
    "summary", "what_happened", "why", "counterfactual", "risks", "confidence_limits"
]
SECTIONS: tuple[SectionName, ...] = (
    "summary",
    "what_happened",
    "why",
    "counterfactual",
    "risks",
    "confidence_limits",
)
SECTION_TITLES = {
    "summary": "Executive summary",
    "what_happened": "What happened (timeline)",
    "why": "Why (mechanisms)",
    "counterfactual": "Counterfactual (A vs B)",
    "risks": "Risks and leading indicators",
    "confidence_limits": "Confidence and limitations",
}


class ReportValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ReportClaim(ReportValue):
    text: str = Field(min_length=1, max_length=1000)
    citations: tuple[str, ...] = Field(min_length=1, max_length=10)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    kind: Literal["fact", "inference", "speculation"]
    round: int = Field(ge=0)
    actor_id: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def citation_shape(self) -> Self:
        if len(set(self.citations)) != len(self.citations):
            raise ValueError("duplicate citation IDs")
        if any(not citation.strip() or len(citation) > 64 for citation in self.citations):
            raise ValueError("citation IDs must contain 1..64 characters")
        return self


class SectionContent(ReportValue):
    claims: tuple[ReportClaim, ...] = Field(default=(), max_length=8)
    abstention: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def evidence_or_abstention(self) -> Self:
        if not self.claims and not self.abstention:
            raise ValueError("a section needs cited claims or an explicit abstention")
        return self


class ReportSection(SectionContent):
    name: SectionName
    status: str = Field(min_length=1, max_length=100)
    tool_calls: int = Field(ge=0, le=10)
    generator_models: tuple[str, ...] = ()


class EventReference(ReportValue):
    run_id: UUID
    event_id: str = Field(min_length=1, max_length=64)


class CitationEvidence(EventReference):
    event: Event
    condition: Literal["control", "treatment"] | None = None


class ClaimReview(ReportValue):
    section: SectionName
    index: int = Field(ge=0, le=7)
    original: ReportClaim
    verdict: Literal["supported", "partially", "unsupported", "unreviewed"]
    reason: str = Field(min_length=1, max_length=1000)
    disposition: Literal["kept", "demoted", "dropped"]
    errors: tuple[str, ...] = ()
    evidence: tuple[CitationEvidence, ...] = ()
    critic_model: str | None = None
    critic_family: str | None = None
    prompt_version: str | None = None


class AnalystReport(ReportValue):
    format_version: Literal["1"] = "1"
    run_ids: tuple[UUID, ...] = Field(min_length=1, max_length=21)
    as_of_round: int = Field(ge=0)
    sections: tuple[ReportSection, ...] = Field(min_length=6, max_length=6)
    citation_sources: tuple[EventReference, ...] = Field(default=(), max_length=480)
    id: UUID | None = None
    created_at: datetime | None = None
    verified: bool = False
    verification_status: Literal["unverified", "complete", "incomplete", "empty"] = "unverified"
    groundedness_score: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    reviews: tuple[ClaimReview, ...] = Field(default=(), max_length=48)
    caveat: str = VALIDITY_CAVEAT

    @model_validator(mode="after")
    def report_shape(self) -> Self:
        if tuple(section.name for section in self.sections) != SECTIONS:
            raise ValueError("all six PRD sections must appear once, in canonical order")
        if len(set(self.run_ids)) != len(self.run_ids):
            raise ValueError("duplicate run IDs")
        keys = [(source.run_id, source.event_id) for source in self.citation_sources]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate citation source")
        if any(source.run_id not in self.run_ids for source in self.citation_sources):
            raise ValueError("citation source belongs to a run outside this report")
        if self.verified != (self.verification_status == "complete"):
            raise ValueError("verified requires a complete verification audit")
        if self.verification_status == "unverified":
            if self.reviews or self.groundedness_score is not None:
                raise ValueError("unverified drafts cannot assert audit results")
        else:
            keys_review = [(review.section, review.index) for review in self.reviews]
            if len(set(keys_review)) != len(keys_review):
                raise ValueError("duplicate claim review")
            for section in self.sections:
                published = []
                for review in self.reviews:
                    if review.section != section.name:
                        continue
                    expected = {"supported": "kept", "partially": "demoted"}.get(
                        review.verdict, "dropped"
                    )
                    if review.disposition != expected:
                        raise ValueError("review disposition contradicts verdict")
                    if review.verdict in {"supported", "partially"}:
                        if review.errors or not review.critic_model or not review.critic_family:
                            raise ValueError("retained claims require a valid Critic verdict")
                        published.append(
                            review.original.model_copy(update={"kind": "speculation"})
                            if expected == "demoted"
                            else review.original
                        )
                if tuple(published) != section.claims:
                    raise ValueError("published claims must match the audit policy")
            if self.verification_status == "complete":
                if not self.reviews or any(r.verdict == "unreviewed" for r in self.reviews):
                    raise ValueError(
                        "complete verification requires every submitted claim reviewed"
                    )
                score = sum(r.verdict == "supported" for r in self.reviews) / len(self.reviews)
                if self.groundedness_score is None or abs(self.groundedness_score - score) > 1e-12:
                    raise ValueError("groundedness must include all submitted claims")
            elif self.groundedness_score is not None:
                raise ValueError("incomplete or empty audits have no groundedness score")
            if self.verification_status == "empty" and (
                self.reviews or any(s.claims for s in self.sections)
            ):
                raise ValueError("empty verification cannot contain claims")
        return self


class RenderedReport(ReportValue):
    report: AnalystReport
    markdown: str
