"use client";

/**
 * The world as a read-only React Flow graph, laid out by dagre (PRD 11.1: no
 * custom graph physics). Entities are nodes and relationships are directed,
 * labelled edges whose width follows strength.
 *
 * It draws the world it is given, not pending table edits: the graph shows what
 * would be approved or what was approved, and the tables are where edits live.
 */
import { useMemo } from "react";
import dagre from "@dagrejs/dagre";
import {
  Background,
  Controls,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useTheme } from "next-themes";
import { Badge } from "@/components/ui/badge";
import type { World } from "@/lib/api";
import { edgeKey } from "./world-tables";

type GraphSource = Pick<World, "entities" | "relationships">;

const NODE_WIDTH = 180;
const NODE_HEIGHT = 56;

type Layout = { nodes: Node[]; edges: Edge[]; dangling: number };

/**
 * Pure: world → positioned nodes and edges. An edge whose endpoint is not an
 * entity cannot be drawn honestly, so it is counted rather than invented.
 */
export function layoutWorld(world: GraphSource): Layout {
  const graph = new dagre.graphlib.Graph();
  graph.setGraph({ rankdir: "LR", nodesep: 32, ranksep: 96, marginx: 16, marginy: 16 });
  graph.setDefaultEdgeLabel(() => ({}));

  const names = new Set(world.entities.map((entity) => entity.name));
  for (const entity of world.entities) {
    graph.setNode(entity.name, { width: NODE_WIDTH, height: NODE_HEIGHT });
  }
  const drawable = world.relationships.filter(
    (edge) => names.has(edge.source) && names.has(edge.target),
  );
  for (const edge of drawable) graph.setEdge(edge.source, edge.target);
  dagre.layout(graph);

  const nodes: Node[] = world.entities.map((entity) => {
    const { x, y } = graph.node(entity.name);
    return {
      id: entity.name,
      // dagre returns centres; React Flow positions are top-left corners.
      position: { x: x - NODE_WIDTH / 2, y: y - NODE_HEIGHT / 2 },
      data: {
        label: (
          <div className="space-y-0.5">
            <div className="truncate text-xs font-medium">{entity.name}</div>
            <div className="text-muted-foreground truncate text-[10px]">{entity.type}</div>
          </div>
        ),
      },
      // The layout runs left to right, so edges leave on the right and arrive on the left.
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
      style: { width: NODE_WIDTH, height: NODE_HEIGHT },
    };
  });

  const edges: Edge[] = drawable.map((edge) => ({
    id: edgeKey(edge),
    source: edge.source,
    target: edge.target,
    label: edge.type,
    markerEnd: { type: MarkerType.ArrowClosed },
    style: { strokeWidth: 1 + 2 * edge.strength },
  }));

  return { nodes, edges, dangling: world.relationships.length - drawable.length };
}

export function WorldGraph({ world }: { world: GraphSource }) {
  const { resolvedTheme } = useTheme();
  const { nodes, edges, dangling } = useMemo(() => layoutWorld(world), [world]);

  return (
    <section className="space-y-2">
      <h2 className="flex items-center gap-2 text-sm font-medium">
        Graph
        <Badge variant="secondary">
          {nodes.length} {nodes.length === 1 ? "node" : "nodes"} · {edges.length}{" "}
          {edges.length === 1 ? "edge" : "edges"}
        </Badge>
      </h2>
      {dangling > 0 ? (
        <p className="text-muted-foreground text-xs">
          {dangling} {dangling === 1 ? "relationship points" : "relationships point"} at an entity
          that is not in this world and {dangling === 1 ? "is" : "are"} not drawn.
        </p>
      ) : null}
      {nodes.length === 0 ? (
        <p className="text-muted-foreground text-sm">No entities to draw.</p>
      ) : (
        <div className="h-[420px] rounded-md border" data-testid="world-graph">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            forceColorMode={resolvedTheme === "light" ? "light" : "dark"}
            nodesDraggable={false}
            nodesConnectable={false}
            elementsSelectable={false}
            fitView
          >
            <Background />
            <Controls showInteractive={false} />
          </ReactFlow>
        </div>
      )}
    </section>
  );
}
