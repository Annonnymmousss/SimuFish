"""Bounded historical questions and memory-backed replies."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.domain.memory import Memory


class AgentQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2000)
    as_of_round: int = Field(ge=0)


class AgentAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    text: str = Field(min_length=1, max_length=4000)
    abstained: bool
    memory_ids: tuple[UUID, ...] = Field(default=(), max_length=8)


class InterrogationReply(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    run_id: UUID
    agent_id: str
    as_of_round: int
    answer: AgentAnswer
    citations: tuple[Memory, ...] = ()
    retrieval_mode: str
