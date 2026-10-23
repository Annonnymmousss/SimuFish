"""The world as a graph: the queries everything downstream asks of it, and a report on its shape.

Entities and relationships are already a graph; this is the part that can answer
questions about it. The questions are not arbitrary — each one is something a later
phase needs and would otherwise invent badly:

* `neighbours` — who a persona can see, which is where Phase 9 gets the agents an
  action may target.
* `path_exists` / `reach` — how far apart two things are, which is the graph term
  in Phase 6's retrieval score. An entity two hops from what an agent cares about
  is more relevant than one in another component entirely.
* `centrality` — who matters structurally. Phase 10's scheduler uses it to decide
  who acts first when not everyone can act every round.
* `communities` — which parts of the market are really one cluster, which is how
  Phase 12 can say "the incumbents moved together" rather than listing six actors.

**Directed truth, undirected questions.** `regulates` and `supplies` have a
direction and the graph keeps it, because "who regulates whom" is not symmetric.
But reachability, community and centrality are asked about *influence*, which flows
both ways along an edge: a supplier is affected by its customer. So those read an
undirected view of the same edges rather than a second graph that could disagree.

**Derived, never stored.** The roadmap's pitfall is a graph in the database and a
graph in memory drifting apart, so this is a cache keyed by a **fingerprint of the
content** rather than by a version number. A version is a promise someone has to
keep; a hash is a fact. If one entity changes, the key changes, and the old graph
is unreachable rather than stale — which also means a draft world mid-review caches
correctly without having a version at all.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

import networkx as nx
from pydantic import BaseModel, ConfigDict, Field

from app.core.logging import get_logger
from app.domain.world import Entity, Relationship

_log = get_logger("app.memory.graph")

#: Above this directed density, a model has related everything to everything —
#: a known extraction failure where every pair of companies "competes_with".
MAX_PLAUSIBLE_DENSITY = 0.5
#: How many entities a report names before it stops listing them.
_MAX_NAMED = 8

FindingCode = Literal[
    "isolated_entity",
    "disconnected_world",
    "too_dense",
    "no_relationships",
    "no_regulator",
]
Severity = Literal["info", "warning"]


class GraphFinding(BaseModel):
    """Something about the graph's shape that a human should look at.

    Never an error. Every one of these is a world that *could* be right — a market
    with no regulator is legal — so the report's job is to put the question in
    front of a reviewer, not to refuse the build.
    """

    model_config = ConfigDict(frozen=True)

    code: FindingCode
    severity: Severity
    message: str
    #: The entities the finding is about, so a review screen can point at them.
    entities: tuple[str, ...] = ()


class GraphReport(BaseModel):
    """What the graph looks like, and what looks wrong with it."""

    model_config = ConfigDict(frozen=True)

    entities: int = Field(ge=0)
    relationships: int = Field(ge=0)
    #: Edges as a fraction of the edges a directed graph this size could have.
    density: float = Field(ge=0.0, le=1.0)
    #: Islands. More than one means a run where two halves never interact.
    components: int = Field(ge=0)
    #: The structurally important entities, most central first, with their scores.
    central: tuple[tuple[str, float], ...] = ()
    findings: tuple[GraphFinding, ...] = ()

    @property
    def warnings(self) -> tuple[GraphFinding, ...]:
        return tuple(finding for finding in self.findings if finding.severity == "warning")


@dataclass(frozen=True, slots=True)
class Neighbour:
    """An entity one edge away, and the edge that got there."""

    name: str
    type: str
    strength: float
    #: `out` when the edge points away from the entity asked about.
    direction: Literal["in", "out"]


class WorldGraph:
    """A world's entities and relationships, with the queries asked of them.

    Built from the domain objects rather than from the database, so it works the
    same on a draft mid-review as on an approved world.
    """

    def __init__(self, entities: Sequence[Entity], relationships: Sequence[Relationship]) -> None:
        self._entities = {entity.name: entity for entity in entities}
        self._graph: nx.DiGraph[str] = nx.DiGraph()
        for entity in entities:
            self._graph.add_node(entity.name, type=entity.type, confidence=entity.confidence)
        for edge in relationships:
            # Both endpoints are entities by the `World` invariant, but a draft
            # mid-build has not been through that, so anything dangling is
            # skipped rather than silently adding a node with no type.
            if edge.source in self._entities and edge.target in self._entities:
                self._graph.add_edge(
                    edge.source,
                    edge.target,
                    type=edge.type,
                    strength=edge.strength,
                    confidence=edge.confidence,
                )

    # ------------------------------------------------------------------ queries

    @property
    def order(self) -> int:
        return int(self._graph.number_of_nodes())

    @property
    def size(self) -> int:
        return int(self._graph.number_of_edges())

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self._graph.nodes)

    def neighbours(self, name: str) -> tuple[Neighbour, ...]:
        """Everything one edge away, in either direction.

        Both directions, because a persona can see who buys from it as readily as
        who it sells to. Direction is reported rather than filtered, so a caller
        that does care can say so.
        """
        if name not in self._graph:
            return ()
        out = [
            Neighbour(other, data["type"], data["strength"], "out")
            for _, other, data in self._graph.out_edges(name, data=True)
        ]
        incoming = [
            Neighbour(other, data["type"], data["strength"], "in")
            for other, _, data in self._graph.in_edges(name, data=True)
        ]
        return tuple(sorted([*out, *incoming], key=lambda n: (-n.strength, n.name)))

    def path_exists(self, source: str, target: str) -> bool:
        """Whether influence can travel between two entities at all.

        Asked of the undirected view: a regulator affects the company it
        regulates, and the company's pricing affects what the regulator looks at.
        """
        if source not in self._graph or target not in self._graph:
            return False
        return bool(nx.has_path(self._undirected(), source, target))

    def distance(self, source: str, target: str) -> int | None:
        """Hops between two entities, or `None` if they are in different islands."""
        if source not in self._graph or target not in self._graph:
            return None
        try:
            return int(nx.shortest_path_length(self._undirected(), source, target))
        except nx.NetworkXNoPath:
            return None

    def reach(self, start: str, hops: int = 2) -> frozenset[str]:
        """Everything within `hops` edges, excluding the starting point.

        The graph half of Phase 6's retrieval score: a memory about an entity two
        hops from what this agent cares about is more relevant than one about an
        entity in another component. Phase 9 calls this with the entity a persona
        belongs to, which is why the argument is a name rather than an agent.
        """
        if start not in self._graph or hops < 1:
            return frozenset()
        within = nx.single_source_shortest_path_length(self._undirected(), start, cutoff=hops)
        return frozenset(name for name in within if name != start)

    def centrality(self, limit: int = 5) -> tuple[tuple[str, float], ...]:
        """The structurally important entities, most central first.

        Betweenness rather than degree: degree says who has the most edges, and
        betweenness says who the market would fall apart without. In a world where
        the regulator touches everything, degree makes it look merely busy while
        betweenness shows it is the only route between two halves.
        """
        if self.order < 3:
            # Betweenness is identically zero on two nodes, which reads as "nobody
            # matters" rather than "the question does not apply yet".
            return tuple((name, 0.0) for name in sorted(self._graph.nodes)[:limit])
        scores = nx.betweenness_centrality(self._undirected())
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return tuple((name, round(score, 4)) for name, score in ranked[:limit])

    def communities(self) -> tuple[frozenset[str], ...]:
        """Clusters that are really one part of the market.

        Greedy modularity, on the undirected view. With fewer than three entities
        or no edges there is nothing to cluster, and saying so beats returning a
        partition that means nothing.
        """
        if self.order < 3 or self.size == 0:
            return (frozenset(self._graph.nodes),) if self.order else ()
        found = nx.community.greedy_modularity_communities(self._undirected())
        return tuple(frozenset(group) for group in found)

    def isolated(self) -> tuple[str, ...]:
        """Entities with no edge at all, in declaration order."""
        return tuple(name for name in self._graph.nodes if self._graph.degree(name) == 0)

    def components(self) -> tuple[frozenset[str], ...]:
        """The islands, largest first."""
        found = sorted(nx.connected_components(self._undirected()), key=len, reverse=True)
        return tuple(frozenset(group) for group in found)

    @property
    def density(self) -> float:
        return round(float(nx.density(self._graph)), 4) if self.order > 1 else 0.0

    def _undirected(self) -> nx.Graph[str]:
        return self._graph.to_undirected(as_view=True)

    # ------------------------------------------------------------------- report

    def report(self) -> GraphReport:
        """What a reviewer should be asked about before this world is used.

        Findings, not errors. Each describes a world that could legitimately be
        this shape, so the report puts the question in front of a human rather
        than refusing the build — which is the same contract the review interrupt
        already has.
        """
        findings: list[GraphFinding] = []

        if isolated := self.isolated():
            findings.append(
                GraphFinding(
                    code="isolated_entity",
                    severity="warning",
                    message=(
                        f"{len(isolated)} entities are connected to nothing. Either a "
                        "relationship was missed or they do not belong to this world."
                    ),
                    entities=isolated[:_MAX_NAMED],
                )
            )

        if self.order and self.size == 0:
            findings.append(
                GraphFinding(
                    code="no_relationships",
                    severity="warning",
                    message=(
                        "No relationships were extracted, so every agent is in its own "
                        "world and nothing can propagate between them."
                    ),
                )
            )
        elif len(components := self.components()) > 1:
            findings.append(
                GraphFinding(
                    code="disconnected_world",
                    severity="warning",
                    message=(
                        f"The world is in {len(components)} unconnected parts; a run would "
                        "be two simulations that never meet."
                    ),
                    entities=tuple(sorted(components[-1]))[:_MAX_NAMED],
                )
            )

        if self.density > MAX_PLAUSIBLE_DENSITY:
            findings.append(
                GraphFinding(
                    code="too_dense",
                    severity="warning",
                    message=(
                        f"Density {self.density} means nearly everything is related to "
                        "everything, which is what extraction does when it relates every "
                        "pair it can name rather than the ties the text states."
                    ),
                )
            )

        if not self._has_regulator():
            findings.append(
                GraphFinding(
                    code="no_regulator",
                    severity="info",
                    message=(
                        "Nothing regulates anything here. Legitimate for an unregulated "
                        "market, and worth a look if the scenario mentioned compliance."
                    ),
                )
            )

        report = GraphReport(
            entities=self.order,
            relationships=self.size,
            density=self.density,
            components=len(self.components()),
            central=self.centrality(),
            findings=tuple(findings),
        )
        if report.warnings:
            _log.info(
                "world.graph_findings",
                codes=[finding.code for finding in report.findings],
                entities=self.order,
                relationships=self.size,
                density=self.density,
            )
        return report

    def _has_regulator(self) -> bool:
        has_regulation = any(
            data.get("type") == "regulation" for _, data in self._graph.nodes(data=True)
        )
        regulates = any(
            data.get("type") == "regulates" for _, _, data in self._graph.edges(data=True)
        )
        return has_regulation or regulates


# ---------------------------------------------------------------------- caching


def fingerprint(entities: Iterable[Entity], relationships: Iterable[Relationship]) -> str:
    """A content hash of everything the graph is built from.

    Sorted first, so the same world in a different order is the same key. Only the
    fields the graph reads go in: a reviewer rewriting a summary does not change
    the shape of the market, and invalidating the cache for it would mean rebuilding
    a graph that is identical.
    """
    payload = {
        "entities": sorted(
            [entity.name, entity.type, round(entity.confidence, 4)] for entity in entities
        ),
        "relationships": sorted(
            [edge.source, edge.target, edge.type, round(edge.strength, 4)] for edge in relationships
        ),
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:32]


class WorldGraphCache:
    """Graphs by content fingerprint, bounded and least-recently-used.

    Bounded because a long-lived process reviewing many worlds would otherwise
    keep every draft it ever saw. Keyed by content because a key that can be
    stale is the bug this cache exists to avoid.
    """

    def __init__(self, max_size: int = 16) -> None:
        self._max_size = max_size
        self._graphs: OrderedDict[str, WorldGraph] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def get(self, entities: Sequence[Entity], relationships: Sequence[Relationship]) -> WorldGraph:
        key = fingerprint(entities, relationships)
        if key in self._graphs:
            self.hits += 1
            self._graphs.move_to_end(key)
            return self._graphs[key]

        self.misses += 1
        graph = WorldGraph(entities, relationships)
        self._graphs[key] = graph
        while len(self._graphs) > self._max_size:
            self._graphs.popitem(last=False)
        return graph

    def __len__(self) -> int:
        return len(self._graphs)
