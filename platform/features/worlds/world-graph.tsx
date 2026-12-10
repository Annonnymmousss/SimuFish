"use client";

/**
 * The world as a relationship web. Two views of one world: its entities and
 * their typed relationships, and its agents and the trust between them.
 *
 * It draws the world it is given, not pending table edits: the graph shows what
 * would be approved or what was approved, and the tables are where edits live.
 */
import { useMemo, useState } from "react";
import { cn } from "cn";
import type { World } from "@/lib/api";
import { ForceGraph, type GraphEdge, type GraphNode } from "@/features/graph/force-graph";
import { edgeKey } from "./world-tables";

type Profile = World["agent_profiles"][number];
type GraphSource = Pick<World, "entities" | "relationships"> & { agent_profiles?: Profile[] };

export const ENTITY_TYPES = ["company", "product", "market", "regulation", "channel", "person"] as const;
export const ARCHETYPES = [
  "startup",
  "customer_smb",
  "customer_enterprise",
  "incumbent",
  "investor",
  "regulator",
  "journalist",
  "influencer",
] as const;

const pct = (value: number) => `${Math.round(value * 100)}%`;

export function entityGraph(world: GraphSource): { nodes: GraphNode[]; edges: GraphEdge[] } {
  const nodes = world.entities.map((entity) => ({
    id: entity.name,
    label: entity.name,
    group: entity.type,
    facts: [
      ["Type", entity.type] as [string, string],
      ["Confidence", pct(entity.confidence)] as [string, string],
      ...(entity.aliases.length ? [["Aliases", entity.aliases.join(", ")] as [string, string]] : []),
    ],
    summary: entity.summary,
  }));
  const edges = world.relationships.map((edge) => ({
    id: edgeKey(edge),
    source: edge.source,
    target: edge.target,
    label: edge.type,
    weight: edge.strength,
  }));
  return { nodes, edges };
}

export function profileNode(profile: Profile): GraphNode {
  return {
    id: profile.agent_id,
    label: profile.name || profile.agent_id,
    group: profile.archetype,
    facts: [
      ["Agent", profile.agent_id],
      ["Archetype", profile.archetype.replaceAll("_", " ")],
      ["Actions", String(profile.action_set.length)],
    ],
    summary: profile.goals.length ? (
      <ul className="list-disc space-y-0.5 pl-4">
        {profile.goals.map((goal) => (
          <li key={goal}>{goal}</li>
        ))}
      </ul>
    ) : undefined,
  };
}

/** Trust that differs from the neutral 0.5 is the only trust worth drawing. */
export function trustEdges(profiles: readonly Profile[]): GraphEdge[] {
  return profiles.flatMap((profile) =>
    Object.entries(profile.trust ?? {})
      .filter(([, value]) => Math.abs(value - 0.5) > 1e-9)
      .map(([other, value]) => ({
        id: `trust:${profile.agent_id}:${other}`,
        source: profile.agent_id,
        target: other,
        label: `trust ${pct(value)}`,
        weight: value,
      })),
  );
}

export function WorldGraph({ world, height = 560 }: { world: GraphSource; height?: number }) {
  const profiles = useMemo(() => world.agent_profiles ?? [], [world.agent_profiles]);
  const [view, setView] = useState<"entities" | "agents">("entities");
  const entities = useMemo(() => entityGraph(world), [world]);
  const agents = useMemo(
    () => ({ nodes: profiles.map(profileNode), edges: trustEdges(profiles) }),
    [profiles],
  );
  const dangling =
    world.relationships.length -
    world.relationships.filter(
      (e) => entities.nodes.some((n) => n.id === e.source) && entities.nodes.some((n) => n.id === e.target),
    ).length;

  const showing = view === "agents" && profiles.length ? agents : entities;

  return (
    <section className="space-y-3">
      {profiles.length ? (
        <div className="bg-muted/60 inline-flex rounded-md border p-0.5" role="tablist" aria-label="Graph view">
          {(["entities", "agents"] as const).map((option) => (
            <button
              key={option}
              type="button"
              role="tab"
              aria-selected={view === option}
              onClick={() => setView(option)}
              className={cn(
                "rounded-[calc(var(--radius)-2px)] px-3 py-1 font-mono text-[11px] tracking-[0.12em] uppercase",
                view === option
                  ? "bg-background text-foreground ring-border ring-1"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {option}
            </button>
          ))}
        </div>
      ) : null}
      {showing.nodes.length === 0 ? (
        <p className="text-muted-foreground text-sm">No entities to draw.</p>
      ) : (
        <ForceGraph
          key={view}
          title={view === "agents" && profiles.length ? "Agent trust web" : "Relationship graph"}
          nodes={showing.nodes}
          edges={showing.edges}
          groups={view === "agents" && profiles.length ? ARCHETYPES : ENTITY_TYPES}
          legendTitle={view === "agents" && profiles.length ? "Archetypes" : "Entity types"}
          height={height}
        />
      )}
      {view === "agents" && profiles.length && agents.edges.length === 0 ? (
        <p className="text-muted-foreground text-xs">
          Every agent starts at neutral trust (50%), so there are no trust links to draw yet.
        </p>
      ) : null}
      {view === "entities" && dangling > 0 ? (
        <p className="text-muted-foreground text-xs">
          {dangling} {dangling === 1 ? "relationship points" : "relationships point"} at an entity
          that is not in this world and {dangling === 1 ? "is" : "are"} not drawn.
        </p>
      ) : null}
    </section>
  );
}
