"""Population priors, bounded regeneration and mechanical screening."""

from __future__ import annotations

import random
from typing import get_args

import pytest
from app.domain.population import (
    HIGH_PRICE,
    LOW_PRICE,
    TEMPLATES,
    PopulationConfig,
    Uniform,
    diversity,
    generate_population,
    initialize_trust,
)
from app.domain.review import ReviewEdits, apply_review
from app.domain.world import ARCHETYPE_ACTIONS, Archetype, Entity, Relationship
from hypothesis import given, settings
from hypothesis import strategies as st


def test_reproducible_without_touching_global_random() -> None:
    before = random.getstate()
    a = generate_population(PopulationConfig())
    assert a == generate_population(PopulationConfig())
    assert random.getstate() == before
    assert a != generate_population(PopulationConfig(seed=8))
    assert len(a.profiles) == 16
    assert {p.archetype for p in a.profiles} == set(get_args(Archetype))
    assert a.report.passed
    for p in a.profiles:
        assert frozenset(p.action_set) == ARCHETYPE_ACTIONS[p.archetype]
        template = next(t for t in TEMPLATES if t.archetype == p.archetype)
        assert all(prior.low <= p.traits[t] <= prior.high for t, prior in template.traits.items())
        assert set(p.trust) == {q.agent_id for q in a.profiles if q.agent_id != p.agent_id}
        assert set(p.trust.values()) == {0.5}


@given(seed=st.integers(min_value=0, max_value=2**32), count=st.integers(8, 64))
@settings(max_examples=100)
def test_population_screen_across_seeds_and_sizes(seed: int, count: int) -> None:
    result = generate_population(PopulationConfig(seed=seed, count=count))
    assert len(result.profiles) == count
    assert result.report.passed
    assert len({p.agent_id for p in result.profiles}) == count
    assert all(0 <= value <= 1 for p in result.profiles for value in p.traits.values())


def test_homogeneous_traits_regenerate_then_fail_closed() -> None:
    templates = tuple(
        t.model_copy(update={"traits": {k: Uniform(low=0.5, high=0.5) for k in t.traits}})
        for t in TEMPLATES
    )
    with pytest.raises(ValueError, match="after 3 attempts"):
        generate_population(PopulationConfig(), templates=templates, max_attempts=3)


def test_missing_archetype_is_refused() -> None:
    with pytest.raises(ValueError, match="eight archetypes"):
        generate_population(PopulationConfig(), templates=TEMPLATES[:-1])


def test_goal_conflict_requires_different_people_with_declared_opposing_goals() -> None:
    profiles = generate_population(PopulationConfig()).profiles
    same = tuple(p.model_copy(update={"goals": ("Everyone should succeed.",)}) for p in profiles)
    assert not diversity(same).conflicting_goals
    assert not diversity(same).passed
    one = (same[0].model_copy(update={"goals": (LOW_PRICE, HIGH_PRICE)}), *same[1:])
    assert not diversity(one).conflicting_goals
    assert diversity(
        (
            same[0].model_copy(update={"goals": (LOW_PRICE,)}),
            same[1].model_copy(update={"goals": (HIGH_PRICE,)}),
            *same[2:],
        )
    ).passed


def test_directed_graph_trust_requires_explicit_identity() -> None:
    profiles = generate_population(PopulationConfig()).profiles
    entities = tuple(
        Entity(
            name=n,
            type="person",
            summary="A synthetic participant.",
            confidence=0.9,
            evidence="Declared participant.",
        )
        for n in ("Alice", "Bob")
    )
    edges = (
        Relationship(
            source="Alice",
            target="Bob",
            type="follows",
            strength=0.9,
            confidence=0.9,
            evidence="Alice follows Bob.",
        ),
    )
    bindings = {profiles[0].agent_id: "Alice", profiles[1].agent_id: "Bob"}
    result = initialize_trust(profiles, entities, edges, bindings)
    assert result[0].trust[profiles[1].agent_id] == 0.9
    assert result[1].trust[profiles[0].agent_id] == 0.5
    assert result[0].agent_id not in result[0].trust
    neutral = initialize_trust(profiles, entities, edges, {})
    assert neutral[0].trust[profiles[1].agent_id] == 0.5
    for bad in ({"ghost": "Alice"}, {profiles[0].agent_id: "Missing"}):
        with pytest.raises(ValueError, match="bindings"):
            initialize_trust(profiles, entities, edges, bad)


@pytest.mark.parametrize(
    "edits",
    [
        {"personas": {"ghost": {"name": "Unknown"}}},
        {"personas": {"customer_smb_1": {"trust": {"ghost": 0.9}}}},
        {"personas": {"customer_smb_1": {"action_set": ["fine"]}}},
        {"personas": {"customer_smb_1": {"resources": {"budget": float("inf")}}}},
    ],
)
def test_invalid_persona_review_is_atomic(edits: dict[str, object]) -> None:
    profiles = [p.model_dump() for p in generate_population(PopulationConfig()).profiles]
    result = apply_review(
        entities=[],
        relationships=[],
        rules=[],
        profiles=profiles,
        edits=ReviewEdits.model_validate(edits),
    )
    assert not result.applied
    assert result.profiles == profiles
    assert not result.changes


def test_homogeneous_first_draw_is_resampled_to_a_valid_population() -> None:
    templates = tuple(
        t.model_copy(update={"traits": {k: Uniform(low=0.2, high=0.6) for k in t.traits}})
        for t in TEMPLATES
    )
    config = PopulationConfig(seed=2, count=8)
    with pytest.raises(ValueError, match="after 1 attempts"):
        generate_population(config, templates=templates, max_attempts=1)
    population = generate_population(config, templates=templates, max_attempts=2)
    assert population.attempts == 2
    assert population.report.passed
