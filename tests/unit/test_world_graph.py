"""The world as a graph: the queries, the report, and the cache that cannot go stale.

Each query here is something a later phase needs, so the tests are written as the
questions those phases will ask rather than as networkx exercises: who can this
persona see, how far does influence travel, who would the market fall apart
without, and which parts of it move together.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.domain.world import Entity, Relationship
from app.memory.graph import (
    MAX_PLAUSIBLE_DENSITY,
    WorldGraph,
    WorldGraphCache,
    fingerprint,
)


def entity(name: str, kind: str = "company", confidence: float = 0.9) -> Entity:
    return Entity.model_validate(
        {
            "name": name,
            "type": kind,
            "summary": f"{name} is part of this market.",
            "confidence": confidence,
            "evidence": f"a mention of {name}",
        }
    )


def edge(
    source: str, target: str, kind: str = "competes_with", strength: float = 0.7
) -> Relationship:
    return Relationship.model_validate(
        {
            "source": source,
            "target": target,
            "type": kind,
            "strength": strength,
            "confidence": 0.8,
            "evidence": f"{source} and {target} are connected",
        }
    )


#: A plausible small market: an entrant and an incumbent competing for one market,
#: a regulator over both, and a channel the entrant uses.
def market() -> tuple[list[Entity], list[Relationship]]:
    entities = [
        entity("Finch HR"),
        entity("Beta Payroll"),
        entity("Indian SMB market", "market"),
        entity("Labour ministry", "regulation"),
        entity("Word of mouth", "channel"),
    ]
    relationships = [
        edge("Finch HR", "Beta Payroll", "competes_with", 0.9),
        edge("Finch HR", "Indian SMB market", "supplies", 0.8),
        edge("Beta Payroll", "Indian SMB market", "supplies", 0.7),
        edge("Labour ministry", "Beta Payroll", "regulates", 0.6),
        edge("Finch HR", "Word of mouth", "follows", 0.4),
    ]
    return entities, relationships


def graph() -> WorldGraph:
    return WorldGraph(*market())


# ------------------------------------------------------------------- the queries


def test_a_graph_holds_what_the_world_holds() -> None:
    built = graph()

    assert built.order == 5
    assert built.size == 5
    assert "Finch HR" in built.names


def test_neighbours_are_who_a_persona_can_see_in_either_direction() -> None:
    """Both directions, because an actor can see who buys from it as readily as
    who it sells to — and the direction is reported, not filtered."""
    found = graph().neighbours("Beta Payroll")

    assert {item.name for item in found} == {"Finch HR", "Indian SMB market", "Labour ministry"}
    by_name = {item.name: item for item in found}
    assert by_name["Indian SMB market"].direction == "out", "Beta supplies the market"
    assert by_name["Labour ministry"].direction == "in", "the ministry regulates Beta"
    assert [item.strength for item in found] == sorted(
        (item.strength for item in found), reverse=True
    ), "strongest tie first"


def test_an_entity_nobody_has_heard_of_has_no_neighbours() -> None:
    assert graph().neighbours("Ghost Corp") == ()


def test_influence_travels_along_an_edge_in_both_directions() -> None:
    """The directed graph is the truth, but reachability is asked about influence:
    a regulator affects the company it regulates, and that company's pricing
    affects what the regulator looks at."""
    built = graph()

    assert built.path_exists("Labour ministry", "Word of mouth"), "via Beta and Finch"
    assert built.distance("Labour ministry", "Word of mouth") == 3
    assert built.distance("Finch HR", "Finch HR") == 0


def test_two_islands_have_no_path_between_them() -> None:
    built = WorldGraph(
        [entity("Finch HR"), entity("Beta Payroll"), entity("Unrelated Co")],
        [edge("Finch HR", "Beta Payroll")],
    )

    assert not built.path_exists("Finch HR", "Unrelated Co")
    assert built.distance("Finch HR", "Unrelated Co") is None


def test_reach_is_everything_within_a_few_hops() -> None:
    """The graph half of Phase 6's retrieval score: a memory about something two
    hops away is more relevant than one about another component entirely."""
    built = graph()

    assert built.reach("Labour ministry", hops=1) == {"Beta Payroll"}
    assert built.reach("Labour ministry", hops=2) == {
        "Beta Payroll",
        "Finch HR",
        "Indian SMB market",
    }
    assert "Word of mouth" in built.reach("Labour ministry", hops=3)


def test_reach_excludes_the_entity_asked_about() -> None:
    assert "Finch HR" not in graph().reach("Finch HR")


@pytest.mark.parametrize("hops", [0, -1])
def test_reach_of_nothing_is_nothing(hops: int) -> None:
    assert graph().reach("Finch HR", hops=hops) == frozenset()


def test_centrality_finds_who_the_market_would_fall_apart_without() -> None:
    """Betweenness rather than degree, and the difference is visible here.

    By degree the market is the busiest node: three entities touch it. By
    betweenness it scores zero, because every pair it connects is already
    connected another way — nothing *routes* through it. The regulator's only way
    in is Beta Payroll, and the channel's only way in is Finch HR, so those two
    carry the structure and tie for first.
    """
    ranked = graph().centrality()
    scores = dict(ranked)

    assert {name for name, _ in ranked[:2]} == {"Beta Payroll", "Finch HR"}
    assert scores["Beta Payroll"] == scores["Finch HR"] > 0, "each is a sole route in"
    assert scores["Word of mouth"] == 0.0, "a leaf is on nobody's path"
    assert scores["Indian SMB market"] == 0.0, "busy by degree, on no shortest path"


def test_centrality_says_nothing_rather_than_zero_on_a_tiny_graph() -> None:
    """Betweenness is identically zero on two nodes, which reads as "nobody
    matters" rather than "the question does not apply yet"."""
    ranked = WorldGraph([entity("Finch HR"), entity("Beta Payroll")], []).centrality()

    assert [name for name, _ in ranked] == ["Beta Payroll", "Finch HR"]
    assert all(score == 0.0 for _, score in ranked)


def test_communities_group_the_parts_that_move_together() -> None:
    """Two clusters joined by one thin edge should come apart into two."""
    entities = [entity(name) for name in ("A", "B", "C", "X", "Y", "Z")]
    relationships = [
        edge("A", "B"),
        edge("B", "C"),
        edge("C", "A"),
        edge("X", "Y"),
        edge("Y", "Z"),
        edge("Z", "X"),
        edge("C", "X", strength=0.1),
    ]

    found = WorldGraph(entities, relationships).communities()

    assert len(found) == 2
    assert {frozenset({"A", "B", "C"}), frozenset({"X", "Y", "Z"})} == set(found)


def test_an_edgeless_world_is_one_community_rather_than_a_meaningless_partition() -> None:
    built = WorldGraph([entity("A"), entity("B"), entity("C")], [])

    assert built.communities() == (frozenset({"A", "B", "C"}),)


def test_an_empty_world_has_no_communities() -> None:
    assert WorldGraph([], []).communities() == ()


def test_a_dangling_edge_in_a_draft_is_skipped_rather_than_inventing_a_node() -> None:
    """`World` forbids these, but a draft mid-build has not been through that, and
    adding the endpoint would create a node with no type."""
    built = WorldGraph([entity("Finch HR")], [edge("Finch HR", "Ghost Corp")])

    assert built.names == ("Finch HR",)
    assert built.size == 0


# -------------------------------------------------------------------- the report


def test_a_plausible_world_reports_its_shape_and_nothing_alarming() -> None:
    report = graph().report()

    assert (report.entities, report.relationships) == (5, 5)
    assert report.components == 1
    assert report.density == pytest.approx(0.25, abs=0.01)
    assert report.warnings == (), "nothing to ask a reviewer about"
    assert {name for name, _ in report.central[:2]} == {"Beta Payroll", "Finch HR"}


def test_an_entity_connected_to_nothing_is_flagged() -> None:
    """Either a relationship was missed or the entity does not belong here. Both
    are worth a human's attention and neither is an error."""
    entities, relationships = market()
    entities.append(entity("Orphan Co"))

    report = WorldGraph(entities, relationships).report()

    [finding] = [f for f in report.findings if f.code == "isolated_entity"]
    assert finding.severity == "warning"
    assert finding.entities == ("Orphan Co",)


def test_a_world_in_two_pieces_is_flagged_as_two_simulations() -> None:
    entities, relationships = market()
    entities += [entity("Far Co"), entity("Other Co")]
    relationships.append(edge("Far Co", "Other Co"))

    report = WorldGraph(entities, relationships).report()

    [finding] = [f for f in report.findings if f.code == "disconnected_world"]
    assert finding.severity == "warning"
    assert set(finding.entities) == {"Far Co", "Other Co"}, "the smaller island is named"
    assert report.components == 2


def test_a_world_with_no_relationships_at_all_says_so_plainly() -> None:
    """The louder case: every agent in its own world, nothing able to propagate."""
    entities, _ = market()

    report = WorldGraph(entities, []).report()

    codes = {finding.code for finding in report.findings}
    assert "no_relationships" in codes
    assert "disconnected_world" not in codes, "one finding, not five islands"


def test_relating_everything_to_everything_is_flagged() -> None:
    """What extraction does when it relates every pair it can name rather than the
    ties the text actually states."""
    entities = [entity(name) for name in ("A", "B", "C", "D")]
    relationships = [edge(left, right) for left in "ABCD" for right in "ABCD" if left != right]

    report = WorldGraph(entities, relationships).report()

    assert report.density > MAX_PLAUSIBLE_DENSITY
    assert "too_dense" in {finding.code for finding in report.findings}


def test_a_world_with_no_regulator_is_noted_but_not_warned_about() -> None:
    """Legitimate for an unregulated market, and worth a look if the scenario
    mentioned compliance — so `info`, not `warning`."""
    entities = [entity("Finch HR"), entity("Beta Payroll")]
    report = WorldGraph(entities, [edge("Finch HR", "Beta Payroll")]).report()

    [finding] = [f for f in report.findings if f.code == "no_regulator"]
    assert finding.severity == "info"
    assert finding not in report.warnings


@pytest.mark.parametrize(
    ("kind", "edge_type"),
    [("regulation", "competes_with"), ("company", "regulates")],
    ids=["a-regulation-entity", "a-regulates-edge"],
)
def test_either_a_regulation_entity_or_a_regulates_edge_counts(kind: str, edge_type: str) -> None:
    built = WorldGraph(
        [entity("Finch HR"), entity("Watchdog", kind)],
        [edge("Watchdog", "Finch HR", edge_type)],
    )

    assert "no_regulator" not in {finding.code for finding in built.report().findings}


def test_an_empty_world_reports_empty_rather_than_dividing_by_zero() -> None:
    report = WorldGraph([], []).report()

    assert (report.entities, report.relationships, report.density) == (0, 0, 0.0)
    assert "no_relationships" not in {f.code for f in report.findings}, "nothing to relate"


# --------------------------------------------------------------------- the cache


def test_the_same_world_is_only_built_once() -> None:
    cache = WorldGraphCache()
    entities, relationships = market()

    first = cache.get(entities, relationships)
    second = cache.get(entities, relationships)

    assert first is second
    assert (cache.hits, cache.misses) == (1, 1)


def test_a_changed_world_gets_a_new_graph_rather_than_a_stale_one() -> None:
    """The pitfall this cache exists to avoid: a key that can be out of date. The
    key *is* the content, so a changed world cannot reach the old graph."""
    cache = WorldGraphCache()
    entities, relationships = market()
    before = cache.get(entities, relationships)

    after = cache.get(entities, [*relationships, edge("Word of mouth", "Beta Payroll")])

    assert after is not before
    assert after.size == before.size + 1


def test_order_does_not_change_the_key() -> None:
    """The same world written two ways is one world."""
    entities, relationships = market()

    assert fingerprint(entities, relationships) == fingerprint(
        list(reversed(entities)), list(reversed(relationships))
    )


def test_editing_a_summary_does_not_invalidate_the_graph() -> None:
    """Only the fields the graph reads are in the key. A reviewer rewriting a
    summary has not changed the shape of the market, and rebuilding an identical
    graph for it would be work for nothing."""
    entities, relationships = market()
    reworded = [
        entities[0].model_copy(update={"summary": "A completely different sentence."}),
        *entities[1:],
    ]

    assert fingerprint(entities, relationships) == fingerprint(reworded, relationships)


def test_changing_a_type_does_invalidate_it() -> None:
    """Because the graph does read the type — the regulator check depends on it."""
    entities, relationships = market()
    retyped = [entities[0].model_copy(update={"type": "product"}), *entities[1:]]

    assert fingerprint(entities, relationships) != fingerprint(retyped, relationships)


def test_the_cache_is_bounded() -> None:
    """A long-lived process reviewing many drafts must not keep every one it saw."""
    cache = WorldGraphCache(max_size=3)

    for index in range(6):
        cache.get([entity(f"Company {index}")], [])

    assert len(cache) == 3


def test_the_least_recently_used_graph_is_the_one_evicted() -> None:
    cache = WorldGraphCache(max_size=2)
    first: list[Any] = [entity("A")]
    second: list[Any] = [entity("B")]
    kept = cache.get(first, [])
    cache.get(second, [])

    cache.get(first, [])  # touches A, so B becomes the oldest
    cache.get([entity("C")], [])  # which evicts B

    assert cache.get(first, []) is kept, "A was used recently and survived"
    before = cache.misses
    cache.get(second, [])
    assert cache.misses == before + 1, "B was the one evicted"
