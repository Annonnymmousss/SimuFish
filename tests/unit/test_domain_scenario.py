"""Domain invariants for Scenario (no database involved)."""

from __future__ import annotations

import pytest
from app.domain.scenario import MAX_SEED_DOCS, ScenarioDraft, ScenarioPatch
from pydantic import ValidationError

GOOD_PROMPT = "A new AI HR-tech startup enters the Indian SMB market at 999 INR per seat."


def test_draft_strips_and_accepts_seed_docs() -> None:
    draft = ScenarioDraft(title="  Entry  ", prompt=GOOD_PROMPT, seed_docs=("  doc one  ",))
    assert draft.title == "Entry"
    assert draft.seed_docs == ("doc one",)


def test_draft_rejects_short_prompt() -> None:
    with pytest.raises(ValidationError):
        ScenarioDraft(title="Entry", prompt="too short")


def test_draft_rejects_blank_seed_doc() -> None:
    with pytest.raises(ValidationError, match="seed document 1 is empty"):
        ScenarioDraft(title="Entry", prompt=GOOD_PROMPT, seed_docs=("ok", "   "))


def test_draft_rejects_too_many_seed_docs() -> None:
    docs = tuple(f"doc {i}" for i in range(MAX_SEED_DOCS + 1))
    with pytest.raises(ValidationError, match="at most 5 seed documents"):
        ScenarioDraft(title="Entry", prompt=GOOD_PROMPT, seed_docs=docs)


def test_draft_is_immutable() -> None:
    draft = ScenarioDraft(title="Entry", prompt=GOOD_PROMPT)
    with pytest.raises(ValidationError):
        draft.title = "changed"  # type: ignore[misc]


def test_draft_forbids_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        ScenarioDraft(title="Entry", prompt=GOOD_PROMPT, rounds=20)  # type: ignore[call-arg]


def test_patch_requires_at_least_one_change() -> None:
    with pytest.raises(ValidationError, match="at least one field"):
        ScenarioPatch()


def test_patch_changes_excludes_unset_fields() -> None:
    patch = ScenarioPatch(title="New title")
    assert patch.changes() == {"title": "New title"}
