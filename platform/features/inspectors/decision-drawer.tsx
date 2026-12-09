"use client";

/**
 * One decision: the action, the rationale the model gave for it, and every
 * memory retrieval returned for that turn in rank order — cited, offered but
 * passed over, or below the agent's evidence threshold.
 */
import { useRef, type RefObject } from "react";
import { useQuery } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { ApiError, api, type Deliberation } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { TITLE_FOCUS, WIDE_SHEET } from "./agent-drawer";
import { Components } from "./retrieval-preview";

type Retrieved = NonNullable<Deliberation["retrieved"]>[number];

const REACHED_RETRIEVAL = new Set(["model", "repair", "provider_error"]);

export function DecisionDrawer({
  runId,
  decision,
  onClose,
  onAgent,
}: {
  runId: string;
  decision: Deliberation | null;
  onClose: () => void;
  onAgent: (agent: string) => void;
}) {
  const title = useRef<HTMLHeadingElement>(null);
  return (
    <Sheet open={decision !== null} onOpenChange={(open) => (open ? null : onClose())}>
      <SheetContent className={WIDE_SHEET} initialFocus={title}>
        {decision ? (
          <Decision runId={runId} decision={decision} onAgent={onAgent} title={title} />
        ) : (
          <SheetHeader>
            <SheetTitle ref={title} tabIndex={-1} className={TITLE_FOCUS}>
              Decision
            </SheetTitle>
          </SheetHeader>
        )}
      </SheetContent>
    </Sheet>
  );
}

function Decision({
  runId,
  decision,
  onAgent,
  title,
}: {
  runId: string;
  decision: Deliberation;
  onAgent: (agent: string) => void;
  title: RefObject<HTMLHeadingElement | null>;
}) {
  const { proposal } = decision;
  const cited = new Set(decision.evidence_ids ?? []);
  const retrieved = decision.retrieved ?? [];
  const details = Object.entries(proposal).filter(
    ([key]) => !["action", "reason", "citations"].includes(key),
  );
  return (
    <>
      <SheetHeader>
        <SheetTitle
          ref={title}
          tabIndex={-1}
          className={`${TITLE_FOCUS} flex flex-wrap items-center gap-2`}
        >
          {decision.agent_id}
          <Badge variant="outline">{proposal.action}</Badge>
          {decision.source !== "model" ? <Badge variant="secondary">{decision.source}</Badge> : null}
        </SheetTitle>
        <SheetDescription>Round {decision.round_number} decision</SheetDescription>
      </SheetHeader>
      <div className="space-y-5 px-4 pb-6 text-sm">
        <section className="space-y-1">
          <h3 className="font-medium">Rationale</h3>
          <p className="whitespace-pre-wrap" data-testid="decision-rationale">
            {proposal.reason || <span className="text-muted-foreground">No reason given.</span>}
          </p>
          {details.length > 0 ? (
            <pre className="bg-muted/40 overflow-x-auto rounded-md border p-2 text-xs">
              {JSON.stringify(Object.fromEntries(details), null, 2)}
            </pre>
          ) : null}
          {decision.error_code ? (
            <p className="text-muted-foreground text-xs">Degraded: {decision.error_code}</p>
          ) : null}
        </section>

        {decision.rejections.length > 0 ? (
          <section className="space-y-1">
            <h3 className="font-medium">Rejected attempts</h3>
            <ul className="space-y-1">
              {decision.rejections.map((event) => (
                <li key={event.id} className="text-destructive text-xs">
                  {event.summary}
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        <section className="space-y-2">
          <h3 className="font-medium">
            Retrieved memories{" "}
            <span className="text-muted-foreground text-xs font-normal">
              {retrieved.length} retrieved · {cited.size} cited
            </span>
          </h3>
          {retrieved.length === 0 ? (
            <p className="text-muted-foreground text-xs">
              {REACHED_RETRIEVAL.has(decision.source)
                ? "This run did not record its retrieved set (recorded from 13.3 on)."
                : "This turn ended before retrieval, so nothing was retrieved."}
              {cited.size > 0 ? ` Cited: ${[...cited].join(", ")}` : ""}
            </p>
          ) : (
            <ol className="space-y-2" aria-label="Retrieved memories">
              {retrieved.map((item, index) => (
                <RetrievedItem
                  key={item.memory_id}
                  runId={runId}
                  agent={decision.agent_id}
                  round={decision.round_number}
                  rank={index + 1}
                  item={item}
                  cited={cited.has(item.memory_id)}
                />
              ))}
            </ol>
          )}
        </section>

        <Button size="sm" variant="outline" onClick={() => onAgent(decision.agent_id)}>
          Open {decision.agent_id}&apos;s inspector
        </Button>
      </div>
    </>
  );
}

function RetrievedItem({
  runId,
  agent,
  round,
  rank,
  item,
  cited,
}: {
  runId: string;
  agent: string;
  round: number;
  rank: number;
  item: Retrieved;
  cited: boolean;
}) {
  // The scoped endpoint returns a memory only as this agent held it at that round.
  const memory = useQuery({
    queryKey: queryKeys.agentMemory(runId, agent, item.memory_id, round),
    queryFn: () => api.getAgentMemory(runId, agent, item.memory_id, round),
    retry: false,
    staleTime: Infinity,
  });
  const pendingRound =
    memory.error instanceof ApiError && memory.error.status === 422
      ? `Readable once round ${round} resolves.`
      : null;
  return (
    <li className="rounded-md border p-2 text-xs" data-cited={cited}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono font-semibold">#{rank}</span>
        {cited ? (
          <Badge>cited</Badge>
        ) : item.citable ? (
          <Badge variant="secondary">offered, not cited</Badge>
        ) : (
          <Badge variant="outline">below evidence threshold</Badge>
        )}
        {memory.data ? (
          <span className="text-muted-foreground">
            {memory.data.kind} · round {memory.data.round}
          </span>
        ) : null}
        <span className="ml-auto font-mono">{item.score.toFixed(3)}</span>
      </div>
      <p className="mt-1">
        {memory.data?.text ??
          (pendingRound || (memory.error ? "Memory unavailable." : "Loading…"))}
      </p>
      <p className="text-muted-foreground mt-1 font-mono text-[11px] break-all">{item.memory_id}</p>
      <Components parts={item.components} />
    </li>
  );
}
