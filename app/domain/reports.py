"""Versioned report shape; citation syntax is not a verdict of semantic support."""

from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


class EventReference(ReportValue):
    run_id: UUID
    event_id: str = Field(min_length=1, max_length=64)


class AnalystReport(ReportValue):
    format_version: Literal["1"] = "1"
    run_ids: tuple[UUID, ...] = Field(min_length=1, max_length=21)
    as_of_round: int = Field(ge=0)
    sections: tuple[ReportSection, ...] = Field(min_length=6, max_length=6)
    citation_sources: tuple[EventReference, ...] = Field(default=(), max_length=480)
    verified: Literal[False] = False
    groundedness_score: None = None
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
        return self


class RenderedReport(ReportValue):
    report: AnalystReport
    markdown: str
