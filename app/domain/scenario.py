"""Scenario: the raw user input that a World is later built from (PRD 5.1)."""

from __future__ import annotations

from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_SEED_DOCS = 5
MAX_SEED_DOC_CHARS = 20_000
MAX_PROMPT_CHARS = 8_000
MIN_PROMPT_CHARS = 20


def _validate_seed_docs(docs: tuple[str, ...]) -> tuple[str, ...]:
    if len(docs) > MAX_SEED_DOCS:
        raise ValueError(f"at most {MAX_SEED_DOCS} seed documents are allowed")
    cleaned: list[str] = []
    for i, doc in enumerate(docs):
        text = doc.strip()
        if not text:
            raise ValueError(f"seed document {i} is empty")
        if len(text) > MAX_SEED_DOC_CHARS:
            raise ValueError(f"seed document {i} exceeds {MAX_SEED_DOC_CHARS} characters")
        cleaned.append(text)
    return tuple(cleaned)


class ScenarioDraft(BaseModel):
    """What a user submits to create a scenario."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=MIN_PROMPT_CHARS, max_length=MAX_PROMPT_CHARS)
    seed_docs: tuple[str, ...] = ()

    @field_validator("seed_docs")
    @classmethod
    def _check_docs(cls, docs: tuple[str, ...]) -> tuple[str, ...]:
        return _validate_seed_docs(docs)


class ScenarioPatch(BaseModel):
    """A partial update. Unset fields are left untouched."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    prompt: str | None = Field(
        default=None, min_length=MIN_PROMPT_CHARS, max_length=MAX_PROMPT_CHARS
    )
    seed_docs: tuple[str, ...] | None = None

    @field_validator("seed_docs")
    @classmethod
    def _check_docs(cls, docs: tuple[str, ...] | None) -> tuple[str, ...] | None:
        return None if docs is None else _validate_seed_docs(docs)

    @model_validator(mode="after")
    def _at_least_one_change(self) -> Self:
        if self.title is None and self.prompt is None and self.seed_docs is None:
            raise ValueError("patch must change at least one field")
        return self

    def changes(self) -> dict[str, object]:
        return self.model_dump(exclude_none=True)


class Scenario(BaseModel):
    """A persisted scenario."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: UUID
    title: str
    prompt: str
    seed_docs: tuple[str, ...]
    created_at: datetime
    updated_at: datetime

    @property
    def seed_doc_count(self) -> int:
        return len(self.seed_docs)
