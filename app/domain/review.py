"""Human review of a drafted world: what a reviewer may change, and the record of it.

A world is never used unreviewed (PRD 4.5), and review is not a yes/no button — a
reviewer *corrects* the model. Two properties make that safe:

* **Edits are merged, never substituted.** A reviewer changes a confidence or a
  type; the evidence span, the aliases resolution folded in, and every field they
  did not touch survive untouched. Accepting a whole replacement list instead
  would silently drop the parts of the draft the review screen never showed —
  and a dropped evidence span is a citation the report can no longer make.
* **Every decision is recorded.** The provenance entry says who decided what,
  when, and which fields moved from which value to which, so a surprising
  simulation result can be traced to a human decision as readily as to a model's.

A review round is **atomic**. If anything in it is refused — a key that is not in
the draft, a rename that collides with another entity, an edit that would violate
a domain constraint — nothing is applied and the whole round comes back with its
reasons. Applying the half that parsed would leave the reviewer looking at a
draft that is neither what the model produced nor what they asked for.

In the domain because three layers need the same shapes: the agents layer applies
them inside a graph node, the services layer stamps and validates them, and the
API layer is their request and response body.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.domain.population import diversity
from app.domain.world import (
    ActionName,
    AgentProfile,
    Enforcement,
    Entity,
    EntityType,
    Fraction,
    Relationship,
    RelationshipType,
    Resource,
    RuleKind,
    Trait,
    WorldRule,
    normalise,
)

#: Where a build has got to. `awaiting_approval` is the *committed* record that a
#: reviewer has been here before; whether a build is waiting right now is a
#: property of the graph's pending interrupt, which cannot drift from reality.
BuildStatus = Literal[
    "extracting", "needs_clarification", "awaiting_approval", "approved", "failed"
]
ReviewDecision = Literal["approve", "revise"]
#: What an edit referred to. Rules have no natural name, so they are keyed by
#: their position in the draft the reviewer was shown; the draft cannot move
#: underneath them, because the graph is suspended while they look at it.
Target = Literal["entity", "relationship", "rule", "persona"]
#: Whether a change was asked for, or followed from one that was. Dropping an
#: entity takes its relationships with it, and that must not read as a human
#: having asked to delete three edges.
Cause = Literal["edit", "cascade"]

type Draft = Mapping[str, Any]
#: How an item in a draft list is addressed by an edit.
type KeyFn = Callable[[int, Draft], str]


def entity_key(_index: int, item: Draft) -> str:
    """Entities are keyed by name: unique by the time resolution has run."""
    return str(item["name"])


def relationship_key(_index: int, item: Draft) -> str:
    """An edge is identified by its endpoints *and* its type: two companies can
    both compete with and supply each other."""
    return f"{item['source']}|{item['type']}|{item['target']}"


def rule_key(index: int, _item: Draft) -> str:
    return str(index)


# --------------------------------------------------------------- what may change


class FieldEdit(BaseModel):
    """A partial update. Unset fields are left exactly as the model wrote them."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")

    def changes(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class EntityEdit(FieldEdit):
    """Every field carries the same constraint as `Entity`, so a malformed edit is
    refused at the API boundary rather than inside a graph node — where the only
    remedy left would be to suspend again and ask."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    type: EntityType | None = None
    summary: str | None = Field(default=None, min_length=3, max_length=300)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    evidence: str | None = Field(default=None, min_length=3, max_length=400)
    aliases: tuple[str, ...] | None = None


class RelationshipEdit(FieldEdit):
    source: str | None = Field(default=None, min_length=1, max_length=120)
    target: str | None = Field(default=None, min_length=1, max_length=120)
    type: RelationshipType | None = None
    strength: float | None = Field(default=None, ge=0.0, le=1.0)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    note: str | None = Field(default=None, max_length=200)


class RuleEdit(FieldEdit):
    kind: RuleKind | None = None
    statement: str | None = Field(default=None, min_length=5, max_length=300)
    enforced_by: Enforcement | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class PersonaEdit(FieldEdit):
    name: str | None = None
    goals: tuple[str, ...] | None = None
    traits: dict[Trait, Fraction] | None = None
    resources: dict[Resource, float] | None = None
    initial_beliefs: tuple[str, ...] | None = None
    action_set: tuple[ActionName, ...] | None = None
    trust: dict[str, Fraction] | None = None


class ReviewEdits(BaseModel):
    """What one review round asks for, keyed by the keys the draft was shown with."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    personas: dict[str, PersonaEdit] = Field(default_factory=dict)
    entities: dict[str, EntityEdit] = Field(default_factory=dict)
    relationships: dict[str, RelationshipEdit] = Field(default_factory=dict)
    rules: dict[str, RuleEdit] = Field(default_factory=dict)
    drop_entities: tuple[str, ...] = ()
    drop_relationships: tuple[str, ...] = ()
    drop_rules: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not (
            self.personas
            or self.entities
            or self.relationships
            or self.rules
            or self.drop_entities
            or self.drop_relationships
            or self.drop_rules
        )


class Review(BaseModel):
    """A reviewer's answer to the approval interrupt."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")

    decision: ReviewDecision
    by: str = Field(min_length=1, max_length=120)
    #: ISO-8601, stamped by the service rather than read from a clock inside the
    #: graph: a node may be replayed, and an audit timestamp that changes on
    #: replay is not an audit timestamp. The resume value is checkpointed, so the
    #: replayed node sees the same instant the reviewer's decision was taken at.
    at: str = Field(min_length=1, max_length=40)
    note: str = Field(default="", max_length=500)
    edits: ReviewEdits = Field(default_factory=ReviewEdits)


# ------------------------------------------------------------------ what changed


class Change(BaseModel):
    """One field moving from one value to another, by one reviewer.

    `before` carries the whole item when the change is a drop, which is what
    makes a deletion reversible from the audit trail alone.
    """

    model_config = ConfigDict(frozen=True)

    target: Target
    key: str
    #: A field name, or `dropped` when the item itself went.
    field: str
    before: Any = None
    after: Any = None
    cause: Cause = "edit"


class ReviewEntry(BaseModel):
    """One decision in a build's history.

    `id` is derived from the position of the decision in that history rather than
    generated, so a replayed node produces the entry it produced the first time
    and the append-only channel deduplicates it instead of doubling it.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    decision: ReviewDecision
    by: str
    at: str
    note: str = ""
    changes: tuple[Change, ...] = ()
    #: Non-empty when the round was refused, so the trail records attempts that
    #: changed nothing as well as the ones that did.
    rejections: tuple[str, ...] = ()


class PendingReview(BaseModel):
    """What the graph asks a reviewer when it suspends.

    It carries the keys rather than the draft: the draft is already on the state
    the inspect endpoint returns, while the keys are the one thing a reviewer
    cannot derive for themselves — rules in particular are addressed by position.
    """

    model_config = ConfigDict(frozen=True)

    question: str = "Approve this world, or revise it."
    #: 1 for the first review of a build, 2 after one revision, and so on.
    revision: int
    persona_keys: tuple[str, ...] = ()
    entity_keys: tuple[str, ...] = ()
    relationship_keys: tuple[str, ...] = ()
    rule_keys: tuple[str, ...] = ()
    #: Why the previous round was refused. Empty on a first review.
    rejected: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReviewApplication:
    """The result of applying one round. Lists are plain dicts because that is
    what graph state holds (LangGraph serialises state on every node)."""

    entities: list[dict[str, Any]]
    relationships: list[dict[str, Any]]
    rules: list[dict[str, Any]]
    profiles: list[dict[str, Any]] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    rejections: list[str] = field(default_factory=list)

    @property
    def applied(self) -> bool:
        return not self.rejections


# ---------------------------------------------------------------------- applying


def apply_review(
    *,
    entities: Sequence[Draft],
    relationships: Sequence[Draft],
    rules: Sequence[Draft],
    edits: ReviewEdits,
    profiles: Sequence[Draft] = (),
) -> ReviewApplication:
    """Merge one review round onto a draft, or refuse the whole round.

    On refusal the draft comes back byte-identical, which is what makes the round
    atomic: there is no partially-edited state for the next review to start from.
    """
    unchanged = ReviewApplication(
        profiles=[dict(item) for item in profiles],
        entities=[dict(item) for item in entities],
        relationships=[dict(item) for item in relationships],
        rules=[dict(item) for item in rules],
    )

    merged_entities, entity_changes, entity_rejections = _merge(
        entities,
        target="entity",
        key_of=entity_key,
        edits=edits.entities,
        drops=edits.drop_entities,
    )
    merged_relationships, relationship_changes, relationship_rejections = _merge(
        relationships,
        target="relationship",
        key_of=relationship_key,
        edits=edits.relationships,
        drops=edits.drop_relationships,
    )
    merged_rules, rule_changes, rule_rejections = _merge(
        rules, target="rule", key_of=rule_key, edits=edits.rules, drops=edits.drop_rules
    )

    merged_profiles, persona_changes, persona_rejections = _merge(
        profiles,
        target="persona",
        key_of=lambda _i, item: str(item["agent_id"]),
        edits=edits.personas,
        drops=(),
    )
    try:
        typed_profiles = [AgentProfile.model_validate(item) for item in merged_profiles]
        if typed_profiles:
            persona_rejections.extend(diversity(typed_profiles).problems)
    except ValidationError as exc:
        persona_rejections.append(f"invalid persona edit: {exc}")

    renames = {
        change.before: change.after
        for change in entity_changes
        if change.target == "entity" and change.field == "name"
    }
    dropped = {
        change.key
        for change in entity_changes
        if change.target == "entity" and change.field == "dropped"
    }
    merged_relationships, cascade_changes = _follow_entities(
        merged_relationships, renames=renames, dropped=dropped
    )

    changes = [
        *persona_changes,
        *entity_changes,
        *relationship_changes,
        *rule_changes,
        *cascade_changes,
    ]
    rejections = [
        *persona_rejections,
        *entity_rejections,
        *relationship_rejections,
        *rule_rejections,
        *_collisions(merged_entities),
        *_dangling(merged_entities, merged_relationships),
        *_self_loops(merged_relationships),
        *_invalid(merged_entities, merged_relationships, merged_rules),
    ]
    if rejections:
        return ReviewApplication(
            profiles=unchanged.profiles,
            entities=unchanged.entities,
            relationships=unchanged.relationships,
            rules=unchanged.rules,
            rejections=rejections,
        )
    return ReviewApplication(
        profiles=[AgentProfile.model_validate(item).model_dump() for item in merged_profiles],
        entities=[Entity.model_validate(item).model_dump() for item in merged_entities],
        relationships=[
            Relationship.model_validate(item).model_dump() for item in merged_relationships
        ],
        rules=[WorldRule.model_validate(item).model_dump() for item in merged_rules],
        changes=changes,
    )


def _merge(
    items: Sequence[Draft],
    *,
    target: Target,
    key_of: KeyFn,
    edits: Mapping[str, FieldEdit],
    drops: Sequence[str],
) -> tuple[list[dict[str, Any]], list[Change], list[str]]:
    """Apply field edits and drops to one list, reporting keys it does not have."""
    keys = [key_of(index, item) for index, item in enumerate(items)]
    known = set(keys)
    rejections = [
        f"{target} {key!r} is not in this draft" for key in [*edits, *drops] if key not in known
    ]

    dropped = set(drops)
    merged: list[dict[str, Any]] = []
    changes: list[Change] = []
    for key, item in zip(keys, items, strict=True):
        if key in dropped:
            changes.append(
                Change(target=target, key=key, field="dropped", before=dict(item), after=None)
            )
            continue
        current = dict(item)
        edit = edits.get(key)
        for name, after in (edit.changes() if edit else {}).items():
            before = current.get(name)
            if before == after:
                continue
            current[name] = after
            changes.append(Change(target=target, key=key, field=name, before=before, after=after))
        merged.append(current)
    return merged, changes, rejections


def _follow_entities(
    relationships: Sequence[Draft],
    *,
    renames: Mapping[Any, Any],
    dropped: set[str],
) -> tuple[list[dict[str, Any]], list[Change]]:
    """Carry entity renames and deletions through to the edges that name them.

    Two of the three rules resolution uses when it folds duplicates: repoint onto
    the surviving name, and drop an edge whose endpoint is gone. Resolution's
    third rule — drop an edge that has become a self-loop — is not needed here,
    because a rename onto a name already in use is refused rather than merged, so
    renaming cannot produce one. An edge a reviewer points at itself *directly*
    is caught by `_self_loops`, and refused for the same reason: they typed it,
    so they should hear about it.
    """
    kept: list[dict[str, Any]] = []
    changes: list[Change] = []
    for item in relationships:
        edge = dict(item)
        key = relationship_key(0, edge)
        source, target = edge["source"], edge["target"]
        if source in dropped or target in dropped:
            changes.append(
                Change(
                    target="relationship",
                    key=key,
                    field="dropped",
                    before=dict(item),
                    cause="cascade",
                )
            )
            continue
        for endpoint in ("source", "target"):
            if edge[endpoint] in renames:
                changes.append(
                    Change(
                        target="relationship",
                        key=key,
                        field=endpoint,
                        before=edge[endpoint],
                        after=renames[edge[endpoint]],
                        cause="cascade",
                    )
                )
                edge[endpoint] = renames[edge[endpoint]]
        kept.append(edge)
    return kept, changes


def _collisions(entities: Sequence[Draft]) -> list[str]:
    """A rename that lands on a name resolution already folded is refused.

    Resolution deduplicated these names once; silently merging two of them again
    because a reviewer retyped one would throw away the entity they were not
    looking at. Which of the two survives is their decision, not ours.
    """
    seen: dict[str, str] = {}
    duplicates: list[str] = []
    for item in entities:
        name = str(item["name"])
        key = normalise(name)
        if key not in seen:
            seen[key] = name
        elif seen[key] == name:
            duplicates.append(f"two entities are now both named {name!r}")
        else:
            # Neither is blamed: which of the two keeps the name is the
            # reviewer's decision, and the message has to let them make it.
            duplicates.append(f"entities {seen[key]!r} and {name!r} are now the same name")
    return duplicates


def _dangling(entities: Sequence[Draft], relationships: Sequence[Draft]) -> list[str]:
    """The same constraint extraction is held to: an edge may only join entities
    that exist. A reviewer may not introduce a node by naming it in an edge."""
    names = {str(item["name"]) for item in entities}
    return [
        f"relationship endpoint {endpoint!r} is not an entity in this draft"
        for item in relationships
        for endpoint in (item["source"], item["target"])
        if endpoint not in names
    ]


def _self_loops(relationships: Sequence[Draft]) -> list[str]:
    """An edge from a thing to itself asserts nothing about the world."""
    return [
        f"relationship {relationship_key(0, item)!r} joins an entity to itself"
        for item in relationships
        if item["source"] == item["target"]
    ]


def _invalid(
    entities: Sequence[Draft], relationships: Sequence[Draft], rules: Sequence[Draft]
) -> list[str]:
    """Last gate: the merged draft must still satisfy the domain models.

    The edit models carry the same field constraints, so this should never fire
    on a request that came through the API — it is here for the paths that do not,
    and because a world that fails its own invariants must never reach a run.
    """
    problems: list[str] = []
    for model, items, target in (
        (Entity, entities, "entity"),
        (Relationship, relationships, "relationship"),
        (WorldRule, rules, "rule"),
    ):
        for item in items:
            try:
                model.model_validate(item)
            except ValidationError as exc:
                problems += [
                    f"{target} {_describe(item)} is invalid: "
                    f"{'.'.join(str(part) for part in error['loc'])} {error['msg']}"
                    for error in exc.errors(include_url=False, include_input=False)
                ]
    return problems


def _describe(item: Draft) -> str:
    return repr(item.get("name") or item.get("statement") or item.get("source") or "?")
