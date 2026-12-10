"use client";

/**
 * A relationship web: coloured dots with labels, curved links, a legend and a
 * details panel for the selected node. Used for the world's entities and for
 * the agents' trust network.
 *
 * Rendering, pan and zoom are React Flow's; the layout is d3-force run to rest
 * once, synchronously, before anything is drawn. Nothing animates and nothing
 * here is hand-written physics, which is what PRD 11.1 rules out. The layout is
 * deterministic (d3 seeds its own jitter), so the same world always draws the
 * same picture.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  forceCenter,
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  forceX,
  forceY,
  type SimulationLinkDatum,
  type SimulationNodeDatum,
} from "d3-force";
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  Controls,
  Handle,
  Panel,
  Position,
  ReactFlow,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
  useReactFlow,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { XIcon } from "lucide-react";
import { useTheme } from "next-themes";
import { cn } from "cn";
import { Button } from "@/components/ui/button";

export type GraphNode = {
  id: string;
  label: string;
  group: string;
  /** Shown in the details panel: label/value rows, then a paragraph. */
  facts?: Array<[string, ReactNode]>;
  summary?: ReactNode;
};

export type GraphEdge = {
  id: string;
  source: string;
  target: string;
  label: string;
  /** 0..1; drawn as width and used as link strength. */
  weight: number;
};

const PALETTE = 8;
const DOT = 10;

/** Group → colour slot, in the order the caller lists the groups; extras are neutral. */
export function groupColour(groups: readonly string[], group: string): string {
  const index = Math.max(0, groups.indexOf(group));
  return index < PALETTE ? `var(--graph-${index + 1})` : "var(--muted-foreground)";
}

type Positioned = SimulationNodeDatum & { id: string };

/** Pure: nodes and edges → resting positions. Exported for tests and reuse. */
export function forceLayout(
  nodes: readonly Pick<GraphNode, "id">[],
  edges: readonly Pick<GraphEdge, "source" | "target" | "weight">[],
): Map<string, { x: number; y: number }> {
  const sim: Positioned[] = nodes.map((node) => ({ id: node.id }));
  const known = new Set(sim.map((n) => n.id));
  const links: Array<SimulationLinkDatum<Positioned> & { weight: number }> = edges
    .filter((edge) => known.has(edge.source) && known.has(edge.target) && edge.source !== edge.target)
    .map((edge) => ({ source: edge.source, target: edge.target, weight: edge.weight }));
  const spread = 50 + 12 * Math.sqrt(sim.length);

  forceSimulation(sim)
    .force(
      "link",
      forceLink<Positioned, (typeof links)[number]>(links)
        .id((n) => n.id)
        .distance(spread)
        .strength((l) => 0.15 + 0.5 * l.weight),
    )
    .force("charge", forceManyBody().strength(-spread * 4))
    .force("collide", forceCollide(28))
    // Weak pull to the middle keeps disconnected nodes on the canvas.
    .force("x", forceX(0).strength(0.07))
    .force("y", forceY(0).strength(0.07))
    .force("center", forceCenter(0, 0))
    .stop()
    .tick(320);

  return new Map(sim.map((n) => [n.id, { x: n.x ?? 0, y: n.y ?? 0 }]));
}

type DotData = { label: string; colour: string; state: "focus" | "near" | "dim" | "idle" };

function DotNode({ data }: NodeProps<Node<DotData>>) {
  // Handles sit on the dot's centre so links meet the dot, not the label.
  const hidden =
    "!pointer-events-none !top-[5px] !left-[5px] !size-px !min-h-0 !min-w-0 !border-0 !opacity-0";
  return (
    // The label is in the flow (not absolute) so fit-to-view keeps it on canvas.
    <div
      className={cn(
        "flex cursor-pointer items-center gap-2 transition-opacity",
        data.state === "dim" ? "opacity-20" : "opacity-100",
      )}
    >
      <Handle type="target" position={Position.Top} isConnectable={false} className={hidden} />
      <Handle type="source" position={Position.Top} isConnectable={false} className={hidden} />
      <span
        className={cn(
          "ring-background block shrink-0 rounded-full ring-2",
          data.state === "focus" && "outline-foreground outline-2 outline-offset-2",
        )}
        style={{ background: data.colour, width: DOT, height: DOT }}
      />
      <span
        className={cn(
          "font-mono text-[10px] leading-none whitespace-nowrap",
          data.state === "focus" || data.state === "near"
            ? "text-foreground font-medium"
            : "text-muted-foreground",
        )}
      >
        {data.label}
      </span>
    </div>
  );
}

type ArcData = { weight: number; bend: number; state: "hot" | "dim" | "idle"; text: string };

/** A quadratic curve between centres; antiparallel links bend to opposite sides. */
function ArcEdge({ id, sourceX, sourceY, targetX, targetY, data }: EdgeProps<Edge<ArcData>>) {
  const dx = targetX - sourceX;
  const dy = targetY - sourceY;
  const bend = data?.bend ?? 0.18;
  const cx = (sourceX + targetX) / 2 - dy * bend;
  const cy = (sourceY + targetY) / 2 + dx * bend;
  const path = `M ${sourceX},${sourceY} Q ${cx},${cy} ${targetX},${targetY}`;
  const hot = data?.state === "hot";
  return (
    <BaseEdge
      id={id}
      path={path}
      // The curve's midpoint, for the label.
      labelX={(sourceX + 2 * cx + targetX) / 4}
      labelY={(sourceY + 2 * cy + targetY) / 4}
      label={hot ? data?.text : undefined}
      labelStyle={{ fontSize: 9, fontFamily: "var(--font-mono)", fill: "var(--muted-foreground)" }}
      labelBgPadding={[3, 1]}
      style={{
        stroke: hot ? "var(--graph-accent)" : "var(--graph-edge)",
        strokeWidth: (hot ? 1.2 : 0.8) + 1.6 * (data?.weight ?? 0.5),
        opacity: data?.state === "dim" ? 0.18 : hot ? 0.95 : 0.85,
        fill: "none",
      }}
    />
  );
}

// A string: in React Flow 13 a bare number is pixels on one path and a fraction on another.
const FIT = { padding: "8%" } as const;

/**
 * Fit once is not enough: the first fit can run before the surrounding grid
 * settles, leaving the web at half size. Re-fit whenever the canvas resizes or
 * the set of nodes changes.
 */
function FitOnResize({ target, nodeCount }: { target: React.RefObject<HTMLDivElement | null>; nodeCount: number }) {
  const { fitView } = useReactFlow();
  useEffect(() => {
    const element = target.current;
    if (!element) return;
    let frame = 0;
    const refit = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => void fitView(FIT));
    };
    const observer = new ResizeObserver(refit);
    observer.observe(element);
    refit();
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [fitView, target, nodeCount]);
  return null;
}

const nodeTypes = { dot: DotNode };
const edgeTypes = { arc: ArcEdge };

export function ForceGraph({
  title,
  nodes,
  edges,
  groups,
  legendTitle,
  groupLabel = (g) => g.replaceAll("_", " "),
  onOpen,
  canOpen = () => true,
  openLabel = "Open",
  height = 560,
  className,
}: {
  title: string;
  nodes: GraphNode[];
  edges: GraphEdge[];
  /** Every possible group, in colour order. */
  groups: readonly string[];
  legendTitle: string;
  groupLabel?: (group: string) => string;
  /** When given, the details panel offers a button that calls it. */
  onOpen?: (id: string) => void;
  /** Which nodes the open button applies to. */
  canOpen?: (id: string) => boolean;
  openLabel?: string;
  height?: number;
  className?: string;
}) {
  const { resolvedTheme } = useTheme();
  const [selected, setSelected] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const focus = selected ?? hovered;
  const container = useRef<HTMLDivElement>(null);

  const byId = useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes]);
  const drawable = useMemo(
    () => edges.filter((e) => byId.has(e.source) && byId.has(e.target) && e.source !== e.target),
    [edges, byId],
  );
  const positions = useMemo(() => forceLayout(nodes, drawable), [nodes, drawable]);
  const neighbours = useMemo(() => {
    if (!focus) return null;
    const near = new Set([focus]);
    for (const e of drawable) {
      if (e.source === focus) near.add(e.target);
      if (e.target === focus) near.add(e.source);
    }
    return near;
  }, [focus, drawable]);

  const flowNodes: Node<DotData>[] = useMemo(
    () =>
      nodes.map((node) => {
        const { x, y } = positions.get(node.id) ?? { x: 0, y: 0 };
        return {
          id: node.id,
          type: "dot",
          position: { x: x - DOT / 2, y: y - DOT / 2 },
          data: {
            label: node.label,
            colour: groupColour(groups, node.group),
            state: !neighbours
              ? "idle"
              : node.id === focus
                ? "focus"
                : neighbours.has(node.id)
                  ? "near"
                  : "dim",
          },
        };
      }),
    [nodes, positions, groups, neighbours, focus],
  );

  const flowEdges: Edge<ArcData>[] = useMemo(() => {
    const pairs = new Set(drawable.map((e) => `${e.source}\u0000${e.target}`));
    return drawable.map((edge) => {
      const reverse = pairs.has(`${edge.target}\u0000${edge.source}`);
      return {
        id: edge.id,
        source: edge.source,
        target: edge.target,
        type: "arc",
        data: {
          weight: edge.weight,
          // Two links between the same pair would overlap; bend them apart.
          bend: reverse ? 0.26 : 0.16,
          text: edge.label,
          state: !focus
            ? "idle"
            : edge.source === focus || edge.target === focus
              ? "hot"
              : "dim",
        },
      };
    });
  }, [drawable, focus]);

  const presentGroups = groups.filter((g) => nodes.some((n) => n.group === g));
  const current = selected ? byId.get(selected) : undefined;
  const links = current
    ? drawable.filter((e) => e.source === current.id || e.target === current.id)
    : [];

  return (
    <div
      ref={container}
      className={cn("bg-background relative overflow-hidden rounded-lg border", className)}
      style={{ height }}
      data-testid="force-graph"
    >
      <ReactFlow
        nodes={flowNodes}
        edges={flowEdges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        forceColorMode={resolvedTheme === "light" ? "light" : "dark"}
        nodesDraggable={false}
        nodesConnectable={false}
        edgesFocusable={false}
        onNodeClick={(_, node) => setSelected((s) => (s === node.id ? null : node.id))}
        onNodeMouseEnter={(_, node) => setHovered(node.id)}
        onNodeMouseLeave={() => setHovered(null)}
        onPaneClick={() => setSelected(null)}
        fitView
        fitViewOptions={FIT}
        minZoom={0.2}
        maxZoom={3}
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="var(--border)" />
        <Panel position="top-left" className="!m-4">
          <p className="eyebrow">{title}</p>
          <p className="text-muted-foreground mt-1 font-mono text-[10px]">
            {nodes.length} nodes · {drawable.length} links
          </p>
        </Panel>
        <Panel position="bottom-left" className="!m-4">
          <div className="bg-background/95 rounded-md border px-3 py-2.5">
            <p className="eyebrow mb-2">{legendTitle}</p>
            <ul className="grid grid-cols-2 gap-x-5 gap-y-1">
              {presentGroups.map((group) => (
                <li key={group} className="flex items-center gap-2 text-[11px] capitalize">
                  <span
                    aria-hidden
                    className="size-2 rounded-full"
                    style={{ background: groupColour(groups, group) }}
                  />
                  {groupLabel(group)}
                </li>
              ))}
            </ul>
          </div>
        </Panel>
        <FitOnResize target={container} nodeCount={nodes.length} />
        <Controls showInteractive={false} position="bottom-right" className="!m-4" />
      </ReactFlow>

      {current ? (
        <aside
          className="bg-background absolute top-4 right-4 z-10 flex max-h-[calc(100%-2rem)] w-72 flex-col overflow-hidden rounded-lg border"
          aria-label="Node details"
        >
          <header className="flex items-center justify-between border-b px-4 py-2.5">
            <span className="eyebrow">Node details</span>
            <div className="flex items-center gap-2">
              <span
                className="rounded-sm px-1.5 py-0.5 font-mono text-[10px] text-white capitalize"
                style={{ background: groupColour(groups, current.group) }}
              >
                {groupLabel(current.group)}
              </span>
              <Button
                variant="ghost"
                size="icon-xs"
                aria-label="Close details"
                onClick={() => setSelected(null)}
              >
                <XIcon />
              </Button>
            </div>
          </header>
          <div className="space-y-4 overflow-y-auto px-4 py-3 text-xs">
            <p className="text-sm font-semibold">{current.label}</p>
            {current.facts?.length ? (
              <dl className="grid grid-cols-[6rem_1fr] gap-x-3 gap-y-1.5">
                {current.facts.map(([label, value]) => (
                  <div key={label} className="contents">
                    <dt className="text-muted-foreground font-mono text-[10px] uppercase">{label}</dt>
                    <dd className="min-w-0 break-words">{value}</dd>
                  </div>
                ))}
              </dl>
            ) : null}
            {current.summary ? (
              <div className="space-y-1">
                <p className="eyebrow">Summary</p>
                <div className="text-muted-foreground leading-relaxed">{current.summary}</div>
              </div>
            ) : null}
            {links.length ? (
              <div className="space-y-1">
                <p className="eyebrow">Links · {links.length}</p>
                <ul className="space-y-0.5">
                  {links.map((link) => {
                    const out = link.source === current.id;
                    const other = byId.get(out ? link.target : link.source);
                    return (
                      <li key={link.id}>
                        <button
                          type="button"
                          className="hover:bg-muted flex w-full items-center gap-2 rounded-sm px-1 py-0.5 text-left"
                          onClick={() => other && setSelected(other.id)}
                        >
                          <span className="text-muted-foreground w-3 font-mono">{out ? "→" : "←"}</span>
                          <span className="text-muted-foreground font-mono text-[10px]">
                            {link.label.replaceAll("_", " ")}
                          </span>
                          <span className="truncate">{other?.label}</span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </div>
            ) : null}
            {onOpen && canOpen(current.id) ? (
              <Button size="sm" className="w-full" onClick={() => onOpen(current.id)}>
                {openLabel}
              </Button>
            ) : null}
          </div>
        </aside>
      ) : null}
    </div>
  );
}
