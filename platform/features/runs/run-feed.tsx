"use client";

/**
 * The run's feed, virtualized by react-virtuoso (PRD 11.1: no custom
 * virtualization). Rounds are sticky group headers; the list follows new rows
 * only while the reader is already at the bottom, so scrolling back to read an
 * earlier round is not yanked away by the next one.
 */
import { useMemo } from "react";
import Link from "next/link";
import { GroupedVirtuoso } from "react-virtuoso";
import { Badge } from "@/components/ui/badge";
import type { Deliberation, StreamRecord } from "@/lib/api";
import { feed, is, isRejection, payload } from "./stream-model";

/** Inspector entry points: an agent's name, and an action's "decision" link. */
export type FeedHandlers = {
  onAgent?: (agent: string) => void;
  onDecision?: (decision: Deliberation) => void;
};

export function RunFeed({
  runId,
  records,
  onAgent,
  onDecision,
}: { runId: string; records: readonly StreamRecord[] } & FeedHandlers) {
  const { rows, groups } = useMemo(() => feed(records), [records]);
  // GroupedVirtuoso keys its flat list, where each group header precedes its rows;
  // `itemContent`'s index, by contrast, counts rows only.
  const keys = useMemo(() => {
    const flat: string[] = [];
    let row = 0;
    groups.forEach((group, index) => {
      flat.push(`round-${index}`);
      for (let n = 0; n < group.count; n += 1) flat.push(`seq-${rows[row++].sequence}`);
    });
    return flat;
  }, [rows, groups]);

  if (rows.length === 0) {
    return (
      <p className="text-muted-foreground rounded-md border p-6 text-sm">
        No actions or events yet. The first round appears here as soon as it resolves.
      </p>
    );
  }

  return (
    <div className="h-[560px] rounded-md border" data-testid="run-feed">
      <GroupedVirtuoso
        style={{ height: "100%" }}
        groupCounts={groups.map((group) => group.count)}
        // "smooth" lagged behind batched rows of varying height and stranded the
        // view a few rows short; an instant follow keeps the newest row in view.
        followOutput={(atBottom) => (atBottom ? "auto" : false)}
        atBottomThreshold={120}
        initialTopMostItemIndex={{ index: "LAST" }}
        groupContent={(index) => {
          const group = groups[index];
          return (
            <div className="bg-background/95 flex items-center gap-2 border-b px-4 py-2 text-xs font-medium backdrop-blur">
              Round {group.round}
              {group.scheduled !== null ? (
                <span className="text-muted-foreground font-normal">
                  {group.scheduled} scheduled
                </span>
              ) : null}
            </div>
          );
        }}
        itemContent={(index) => (
          <FeedRow runId={runId} record={rows[index]} onAgent={onAgent} onDecision={onDecision} />
        )}
        computeItemKey={(index) => keys[index] ?? index}
      />
    </div>
  );
}

type RowProps = { runId: string; record: StreamRecord } & FeedHandlers;

function FeedRow(props: RowProps) {
  return (
    <div className="border-b px-4 py-2 text-sm last:border-b-0">
      <RowBody {...props} />
    </div>
  );
}

function RowBody({ runId, record, onAgent, onDecision }: RowProps) {
  if (is(record, "action")) {
    const turn = payload(record);
    return (
      <div className="space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          {onAgent ? (
            <button
              type="button"
              className="font-medium underline-offset-2 hover:underline"
              onClick={() => onAgent(turn.agent_id)}
            >
              {turn.agent_id}
            </button>
          ) : (
            <span className="font-medium">{turn.agent_id}</span>
          )}
          <Badge variant="outline">{turn.proposal.action}</Badge>
          {turn.source !== "model" ? <Badge variant="secondary">{turn.source}</Badge> : null}
          {turn.rejections.length > 0 ? (
            <Badge variant="destructive">{turn.rejections.length} rejected</Badge>
          ) : null}
          {onDecision ? (
            <button
              type="button"
              className="text-muted-foreground ml-auto text-xs underline"
              onClick={() => onDecision(turn)}
            >
              decision
            </button>
          ) : null}
        </div>
        {turn.proposal.reason ? (
          <p className="text-muted-foreground line-clamp-2 text-xs">{turn.proposal.reason}</p>
        ) : null}
      </div>
    );
  }
  if (is(record, "event") || is(record, "belief_changed")) {
    const event = payload(record);
    const belief = record.kind === "belief_changed";
    return (
      <div className="flex flex-wrap items-start gap-2">
        {belief ? (
          <Badge variant="secondary">belief</Badge>
        ) : isRejection(record) ? (
          <Badge variant="destructive">rejected</Badge>
        ) : (
          <Badge variant="outline">{event.visibility}</Badge>
        )}
        <span className="min-w-0 flex-1">{event.summary}</span>
        {belief ? null : (
          <Link
            className="text-muted-foreground text-xs underline"
            href={`/runs/${encodeURIComponent(runId)}/events?event_id=${encodeURIComponent(event.id)}`}
          >
            event
          </Link>
        )}
      </div>
    );
  }
  if (is(record, "error")) {
    const error = payload(record);
    return (
      <div className="flex items-center gap-2">
        <Badge variant="destructive">error</Badge>
        <span>
          {error.reason.replaceAll("_", " ")} · run {error.status}
          {error.code ? ` (${error.code})` : ""}
        </span>
      </div>
    );
  }
  return null;
}
