/**
 * Who acted on whom in a run, from its stream records: an accepted action aimed
 * at another agent (a DM, a poach), at another agent's event (a reply, an
 * amplification) or at a world entity (a review, a purchase) is one link. Pure,
 * so the web is a reading of the evidence in the feed rather than a separate
 * source. Entity targets come back with the `entity:` prefix.
 */
import type { StreamRecord } from "@/lib/api";
import type { GraphEdge } from "@/features/graph/force-graph";
import { is, payload } from "./stream-model";

type Target = { kind?: string; id?: string };

export const ENTITY_PREFIX = "entity:";

export function interactionEdges(records: readonly StreamRecord[], agents: ReadonlySet<string>): GraphEdge[] {
  const authors = new Map<string, string>();
  for (const record of records) {
    if (is(record, "event")) {
      const event = payload(record);
      authors.set(event.id, event.actor_id);
    }
  }
  const counts = new Map<string, { source: string; target: string; kinds: Map<string, number> }>();
  for (const record of records) {
    if (!is(record, "action")) continue;
    const turn = payload(record);
    if (turn.rejections.length > 0) continue;
    const proposal = turn.proposal as { action: string; target?: Target };
    const target = proposal.target;
    const other =
      target?.kind === "agent"
        ? target.id
        : target?.kind === "event" && target.id
          ? authors.get(target.id)
          : target?.kind === "entity" && target.id
            ? `${ENTITY_PREFIX}${target.id}`
            : undefined;
    if (!other || other === turn.agent_id || !agents.has(turn.agent_id)) continue;
    if (!other.startsWith(ENTITY_PREFIX) && !agents.has(other)) continue;
    const key = `${turn.agent_id}\u0000${other}`;
    const entry = counts.get(key) ?? { source: turn.agent_id, target: other, kinds: new Map() };
    entry.kinds.set(proposal.action, (entry.kinds.get(proposal.action) ?? 0) + 1);
    counts.set(key, entry);
  }
  const totals = [...counts.values()].map((e) => [...e.kinds.values()].reduce((a, b) => a + b, 0));
  const most = Math.max(1, ...totals);
  return [...counts.values()].map((entry, index) => ({
    id: `act:${entry.source}:${entry.target}`,
    source: entry.source,
    target: entry.target,
    label: [...entry.kinds.entries()].map(([kind, n]) => (n > 1 ? `${kind} ×${n}` : kind)).join(", "),
    weight: totals[index] / most,
  }));
}
