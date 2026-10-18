"""World objects: what a scenario becomes once it has been read.

Minimal on purpose. Phase 3.2 needs typed values to move through the build graph;
Phase 4 deepens this — invariants, property tests, embedding-based entity
resolution, graph metrics and provenance back to the source span.

Closed enums rather than free text, for the reason the prompt contract gives:
every constraint the schema expresses is one the repair loop can quote back.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EntityType = Literal["company", "product", "market", "regulation", "channel", "person"]
RelationshipType = Literal[
    "competes_with", "regulates", "invests_in", "follows", "supplies", "buys_from"
]
#: `code` rules are arithmetic the referee enforces; `llm` rules need judgement.
RuleKind = Literal["budget", "capacity", "legal", "diffusion", "pricing"]
Enforcement = Literal["code", "llm"]

#: Below this, an extraction is reported as unclear rather than acted on.
MIN_CONFIDENCE = 0.6


class Entity(BaseModel):
    """A node of the world graph."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    type: EntityType
    summary: str = Field(min_length=3, max_length=300)
    confidence: float = Field(ge=0.0, le=1.0)
    #: Quoted from the source text, so every entity can be traced back to it.
    evidence: str = Field(min_length=3, max_length=400)
    #: Alternative spellings folded in during resolution.
    aliases: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        """Normalised identity: what resolution deduplicates on."""
        return normalise(self.name)


class Relationship(BaseModel):
    """An edge of the world graph. Both endpoints must be extracted entities."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    source: str = Field(min_length=1, max_length=120)
    target: str = Field(min_length=1, max_length=120)
    type: RelationshipType
    strength: float = Field(ge=0.0, le=1.0)
    confidence: float = Field(ge=0.0, le=1.0)
    note: str = Field(default="", max_length=200)


class WorldRule(BaseModel):
    """A hard constraint of the world.

    `enforced_by` is the important field: anything the referee can compute, it
    computes, because a model doing arithmetic is a source of drift (PRD 9.3).
    """

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    kind: RuleKind
    statement: str = Field(min_length=5, max_length=300)
    enforced_by: Enforcement
    confidence: float = Field(ge=0.0, le=1.0)


#: Word-shaped, since punctuation is already stripped before matching.
_LEGAL_SUFFIXES = (
    "incorporated",
    "corporation",
    "limited",
    "inc",
    "llc",
    "ltd",
    "corp",
    "plc",
    "gmbh",
    "pvt",
    "co",
)


def normalise(name: str) -> str:
    """Fold case, punctuation and legal suffixes, so "Acme Inc." == "ACME".

    Deliberately conservative: it only removes what is never meaningful. Phase 4
    adds embedding similarity for the cases this cannot catch, where the risk of
    merging two genuinely different competitors starts to matter.
    """
    kept = "".join(character if character.isalnum() else " " for character in name.lower())
    folded = " ".join(kept.split())
    # Iteratively, because "Acme Pvt Ltd" carries two of them.
    changed = True
    while changed:
        changed = False
        for suffix in _LEGAL_SUFFIXES:
            if folded.endswith(f" {suffix}"):
                folded = folded[: -len(suffix) - 1].strip()
                changed = True
                break
    return folded
