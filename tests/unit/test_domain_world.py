"""World invariants, checked by example and by property.

The example tests say what the rules are. The `hypothesis` tests say the rules
hold for inputs nobody thought to write down — which is the half that matters,
because these objects are built from whatever a model extracted from arbitrary
text, and the interesting inputs are the ones a test author would not invent.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from app.domain.world import (
    ARCHETYPE_ACTIONS,
    AgentProfile,
    Archetype,
    Entity,
    Relationship,
    World,
    WorldRule,
    normalise,
)
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

# --------------------------------------------------------------------- builders


def entity(name: str = "Acme HR", **overrides: Any) -> Entity:
    return Entity.model_validate(
        {
            "name": name,
            "type": "company",
            "summary": f"{name} takes part in this market.",
            "confidence": 0.9,
            "evidence": "a new AI HR-tech startup enters",
            **overrides,
        }
    )


def edge(source: str = "Acme HR", target: str = "Beta Payroll", **overrides: Any) -> Relationship:
    return Relationship.model_validate(
        {
            "source": source,
            "target": target,
            "type": "competes_with",
            "strength": 0.7,
            "confidence": 0.8,
            "evidence": "competing for the same Indian SMB buyers",
            **overrides,
        }
    )


def rule(kind: str = "pricing", **overrides: Any) -> WorldRule:
    return WorldRule.model_validate(
        {
            "kind": kind,
            "statement": "Seats cannot be sold below 999 INR.",
            "enforced_by": "code",
            "confidence": 0.8,
            "evidence": "999 INR per seat",
            **overrides,
        }
    )


def profile(
    agent_id: str = "buyer_1", archetype: Archetype = "customer_smb", **o: Any
) -> AgentProfile:
    return AgentProfile.model_validate(
        {
            "agent_id": agent_id,
            "archetype": archetype,
            "name": "Rohit, ops lead at a 40-person firm",
            "goals": ("Keep payroll costs under control.",),
            "action_set": ("wait", "trial"),
            **o,
        }
    )


def world(**overrides: Any) -> World:
    return World.model_validate(
        {
            "id": uuid4(),
            "scenario_id": uuid4(),
            "version": 1,
            "entities": (entity(), entity("Beta Payroll")),
            "relationships": (edge(),),
            "rules": (rule(),),
            **overrides,
        }
    )


# --------------------------------------------------------- entities and edges


def test_a_world_holds_what_a_scenario_became() -> None:
    built = world(agent_profiles=(profile(),))

    assert built.entity_names == {"Acme HR", "Beta Payroll"}
    assert built.agent_ids == ("buyer_1",)
    assert built.code_enforced_rules == built.rules
    assert built.approved_by_human is False, "a world is never used unreviewed"


def test_two_spellings_of_one_entity_cannot_both_be_in_a_world() -> None:
    """The same rule resolution applies as a transformation, stated as an invariant:
    two spellings means every retrieval splits its evidence between them."""
    with pytest.raises(ValidationError, match="same entity"):
        world(entities=(entity("Acme Inc."), entity("ACME")))


def test_a_relationship_may_not_name_an_entity_that_is_not_here() -> None:
    """Extraction can invent a node by naming it in an edge. So can a reviewer."""
    with pytest.raises(ValidationError, match="not an entity here"):
        world(relationships=(edge(target="Ghost Corp"),))


def test_an_edge_from_a_thing_to_itself_is_refused() -> None:
    with pytest.raises(ValidationError, match="joins an entity to itself"):
        world(relationships=(edge(target="Acme HR"),))


def test_an_alias_is_not_an_endpoint() -> None:
    """Resolution repoints edges onto surviving names, so by the time a world is
    built an alias in an edge means resolution was skipped."""
    with pytest.raises(ValidationError, match="not an entity here"):
        world(
            entities=(entity("ACME", aliases=("Acme Inc.",)), entity("Beta Payroll")),
            relationships=(edge(source="Acme Inc."),),
        )


def test_an_entity_is_reachable_by_its_aliases() -> None:
    built = world(
        entities=(entity("ACME", aliases=("Acme Inc.",)), entity("Beta Payroll")),
        relationships=(),
    )

    assert built.entity("Acme Inc.") is built.entities[0], "what the review screen looks up"
    assert built.entity("Nobody") is None


def test_an_empty_world_is_not_a_world() -> None:
    with pytest.raises(ValidationError):
        world(entities=())


def test_a_version_starts_at_one() -> None:
    with pytest.raises(ValidationError):
        world(version=0)


# ------------------------------------------------------------------- personas


def test_an_agent_may_not_be_given_an_action_its_archetype_cannot_take() -> None:
    """ "An agent cannot emit anything outside its own action set" is true by
    construction here, rather than by the referee remembering to check."""
    with pytest.raises(ValidationError, match="may not fine"):
        profile(action_set=("wait", "fine"))


def test_every_archetype_may_wait() -> None:
    """A loop needs a legal no-op, and the first live round showed that waiting is
    the honest answer for an agent with nothing to go on."""
    assert all("wait" in actions for actions in ARCHETYPE_ACTIONS.values())


def test_an_agent_cannot_trust_itself() -> None:
    with pytest.raises(ValidationError, match="trust weight for itself"):
        profile(trust={"buyer_1": 1.0})


def test_an_agent_needs_a_goal_and_an_action() -> None:
    with pytest.raises(ValidationError):
        profile(goals=())
    with pytest.raises(ValidationError):
        profile(action_set=())


def test_a_duplicated_action_is_refused() -> None:
    with pytest.raises(ValidationError, match="duplicates"):
        profile(action_set=("wait", "wait"))


def test_trust_in_someone_who_is_not_in_this_world_is_refused() -> None:
    """The same defect as a dangling edge: a weight on retrieval pointing at nobody
    silently weights nothing."""
    with pytest.raises(ValidationError, match="not in this world"):
        world(agent_profiles=(profile(trust={"ghost": 0.5}),))


def test_two_agents_cannot_share_an_id() -> None:
    with pytest.raises(ValidationError, match="duplicate agent ids"):
        world(agent_profiles=(profile(), profile(name="Someone else")))


def test_agents_may_trust_each_other() -> None:
    built = world(
        agent_profiles=(
            profile("buyer_1", trust={"rival_1": 0.2}),
            profile("rival_1", "incumbent", action_set=("wait", "price_change")),
        )
    )

    assert built.agent_ids == ("buyer_1", "rival_1")


def test_a_profile_is_frozen_once_the_run_can_see_it() -> None:
    """Two runs are comparable only if nothing but the intervention differs."""
    with pytest.raises(ValidationError):
        profile().name = "Someone else"  # type: ignore[misc]


# ------------------------------------------------------------------ properties

#: Entity names that survive stripping: at least one alphanumeric character.
names = st.text(
    alphabet=st.characters(min_codepoint=32, max_codepoint=126), min_size=1, max_size=60
).filter(lambda value: any(character.isalnum() for character in value))
fractions = st.floats(min_value=0.0, max_value=1.0, allow_nan=False)
out_of_range = st.floats(allow_nan=False, allow_infinity=False).filter(
    lambda value: not 0.0 <= value <= 1.0
)


@given(name=names, confidence=fractions)
def test_any_fraction_in_range_is_accepted(name: str, confidence: float) -> None:
    assert entity(name, confidence=confidence).confidence == confidence


@given(value=out_of_range)
def test_no_fraction_outside_the_range_is_ever_accepted(value: float) -> None:
    """Strengths, confidences, traits and trust are all the same type, so one
    property covers every one of them."""
    with pytest.raises(ValidationError):
        entity(confidence=value)
    with pytest.raises(ValidationError):
        edge(strength=value)
    with pytest.raises(ValidationError):
        rule(confidence=value)
    with pytest.raises(ValidationError):
        profile(traits={"patience": value})
    with pytest.raises(ValidationError):
        profile(trust={"other": value})


@given(source=names, target=names)
@settings(max_examples=50)
def test_an_edge_is_accepted_exactly_when_both_endpoints_are_entities(
    source: str, target: str
) -> None:
    """One property, both directions: the invariant is not "usually dangling edges
    are caught", it is that an edge holds if and only if its endpoints are here."""
    assume(normalise(source) != normalise(target))
    assume(source.strip() and target.strip())
    entities = (entity(source), entity(target))

    world(entities=entities, relationships=(edge(source=source.strip(), target=target.strip()),))

    with pytest.raises(ValidationError, match="not an entity here"):
        world(
            entities=(entities[0],), relationships=(edge(source=source.strip(), target="Nobody"),)
        )


@given(name=names)
def test_an_entity_can_never_be_duplicated_however_its_name_is_spelled(name: str) -> None:
    """Whatever the name, the same name twice is one entity, not two."""
    with pytest.raises(ValidationError, match="same entity"):
        world(entities=(entity(name), entity(name.upper())))


@given(archetype=st.sampled_from(sorted(ARCHETYPE_ACTIONS)))
def test_an_archetype_accepts_its_own_actions_and_no_others(archetype: Archetype) -> None:
    allowed = ARCHETYPE_ACTIONS[archetype]
    built = profile(archetype=archetype, action_set=tuple(sorted(allowed)))

    assert built.allowed_actions == allowed
    for illegal in sorted(set(ARCHETYPE_ACTIONS["regulator"] | {"buy"}) - allowed):
        with pytest.raises(ValidationError, match="may not"):
            profile(archetype=archetype, action_set=("wait", illegal))


@given(name=names)
def test_normalising_a_name_is_idempotent_and_case_blind(name: str) -> None:
    """The property resolution rests on: if `normalise` were not idempotent, folding
    twice would produce a different graph than folding once."""
    once = normalise(name)
    assert normalise(once) == once
    assert normalise(name.upper()) == once
    assert normalise(f"  {name}  ") == once


@given(name=names, suffix=st.sampled_from(["Inc.", "Ltd", "LLC", "Pvt Ltd", "GmbH"]))
def test_a_legal_suffix_never_changes_which_entity_a_name_refers_to(name: str, suffix: str) -> None:
    assume(normalise(name))
    assert normalise(f"{name} {suffix}") == normalise(name)


@given(
    entities=st.lists(names, min_size=1, max_size=6, unique_by=normalise),
    approved=st.booleans(),
)
@settings(max_examples=50)
def test_any_valid_world_survives_a_round_trip(entities: list[str], approved: bool) -> None:
    """Serialisation is not an afterthought: a world is stored, replayed from a
    checkpoint and sent over HTTP, and must mean the same thing each time."""
    assume(all(name.strip() for name in entities))
    built = world(
        entities=tuple(entity(name) for name in entities),
        relationships=(),
        approved_by_human=approved,
    )

    assert World.model_validate(built.model_dump()) == built
    assert World.model_validate_json(built.model_dump_json()) == built
