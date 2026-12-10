"use client";

import { useMemo } from "react";
import type { StreamRecord, World } from "@/lib/api";
import { ForceGraph } from "@/features/graph/force-graph";
import { ARCHETYPES, profileNode, trustEdges } from "@/features/worlds/world-graph";
import { ENTITY_PREFIX, interactionEdges } from "./interactions";

const GROUPS = [...ARCHETYPES, "world_entity"] as const;

/**
 * The run's agents as a web: links are accepted actions one agent aimed at
 * another, growing as the stream arrives. Before the first interaction it falls
 * back to the world's non-neutral trust.
 */
export function AgentWeb({
  profiles,
  records,
  onOpen,
}: {
  profiles: World["agent_profiles"];
  records: readonly StreamRecord[];
  onOpen: (agentId: string) => void;
}) {
  const ids = useMemo(() => new Set(profiles.map((p) => p.agent_id)), [profiles]);
  const acted = useMemo(() => interactionEdges(records, ids), [records, ids]);
  const edges = acted.length ? acted : trustEdges(profiles);
  const nodes = useMemo(() => {
    // World entities appear only once an agent has acted on one.
    const targeted = new Set(
      acted.map((e) => e.target).filter((target) => target.startsWith(ENTITY_PREFIX)),
    );
    return [
      ...profiles.map(profileNode),
      ...[...targeted].map((id) => ({
        id,
        label: id.slice(ENTITY_PREFIX.length),
        group: "world_entity",
        facts: [["Kind", "world entity"] as [string, string]],
      })),
    ];
  }, [profiles, acted]);

  return (
    <ForceGraph
      title={acted.length ? "Agent interaction web" : "Agent trust web"}
      nodes={nodes}
      edges={edges}
      groups={GROUPS}
      legendTitle="Agents & entities"
      onOpen={onOpen}
      canOpen={(id) => !id.startsWith(ENTITY_PREFIX)}
      openLabel="Inspect agent"
      height={520}
    />
  );
}
