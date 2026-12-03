"""Bounded read requests and unverified Analyst drafts, before the report contract."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.reports import SECTIONS as SECTIONS
from app.domain.reports import SectionContent

ToolName = Literal[
    "query_events", "get_metric_series", "get_agent_actions", "search_memories", "get_divergence"
]


class AnalystQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: ToolName
    agent: str | None = Field(default=None, min_length=1, max_length=64)
    metric: str | None = Field(default=None, min_length=1, max_length=160)
    text: str = Field(default="", max_length=200)
    round_from: int = Field(default=0, ge=0)
    round_to: int | None = Field(default=None, ge=0)
    visibility: Literal["public", "private", "dm"] | None = None
    accepted: bool | None = None
    offset: int = Field(default=0, ge=0, le=100_000)
    limit: int = Field(default=20, ge=1, le=50)

    @model_validator(mode="after")
    def required_arguments(self) -> "AnalystQuery":
        if self.tool in {"get_agent_actions", "search_memories"} and self.agent is None:
            raise ValueError("this tool requires agent")
        if self.tool == "get_metric_series" and self.metric is None:
            raise ValueError("get_metric_series requires metric")
        if self.round_to is not None and self.round_to < self.round_from:
            raise ValueError("round_to precedes round_from")
        return self


class AnalystBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tool_calls: int = Field(default=4, ge=1, le=10)
    output_tokens: int = Field(default=1600, ge=600, le=4096)


class AnalystDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: AnalystQuery | None = None
    draft: str = Field(default="", max_length=6000)
    section: SectionContent | None = None

    @model_validator(mode="after")
    def one_action(self) -> "AnalystDecision":
        if sum((self.query is not None, bool(self.draft.strip()), self.section is not None)) != 1:
            raise ValueError("supply exactly one query, prose draft or structured section")
        return self
