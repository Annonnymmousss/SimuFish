"use client";

/**
 * Run status, pause / resume / cancel, and the live token-and-cost badge.
 *
 * Controls are cooperative: the server records the *requested* action and the
 * run honours it at its next safe point, so the UI shows "pause requested" until
 * the status itself changes rather than pretending the click took effect.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ApiError, api, type RunReport, type StreamRecord } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { tick, usage } from "./stream-model";
import type { StreamStatus } from "./use-run-stream";

type Status = RunReport["execution"]["status"];
type Control = "pause" | "resume" | "cancel";

const ACTIVE: ReadonlySet<Status> = new Set(["running", "finalizing", "paused"]);

/**
 * A control was requested and the run has not reached it yet. Pausing and
 * resuming emit no stream record, so this is the only time the page polls.
 */
export function controlPending(report: RunReport): boolean {
  const { status } = report.execution;
  const requested = report.requested_action;
  return (
    ACTIVE.has(status) &&
    ((requested === "paused" && status !== "paused") ||
      (requested === "running" && status === "paused") ||
      requested === "cancelled")
  );
}

export function useRunReport(runId: string, records: readonly StreamRecord[]) {
  // Keyed by the latest round boundary, so status refreshes once per round; it
  // polls only while a requested control is still on its way to the run.
  return useQuery({
    queryKey: queryKeys.run(runId, tick(records)),
    queryFn: () => api.getRun(runId),
    placeholderData: keepPreviousData,
    refetchInterval: (query) =>
      query.state.data && controlPending(query.state.data) ? 1000 : false,
  });
}

export function RunControls({
  runId,
  report,
  records,
  stream,
}: {
  runId: string;
  report: RunReport;
  records: readonly StreamRecord[];
  stream: StreamStatus;
}) {
  const queryClient = useQueryClient();
  const control = useMutation({
    mutationFn: (action: Control) => api.controlRun(runId, action),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["run", runId] }),
  });
  const cost = useQuery({
    queryKey: queryKeys.runCost(runId, tick(records)),
    queryFn: () => api.getRunCost(runId),
    placeholderData: keepPreviousData,
  });
  const live = usage(records);

  const status = report.execution.status;
  const requested = report.requested_action;
  const pending = controlPending(report);

  return (
    <section className="flex flex-wrap items-center gap-3" aria-label="Run controls">
      <Badge variant={status === "running" ? "default" : "secondary"}>{status}</Badge>
      {report.execution.reason ? (
        <span className="text-muted-foreground text-xs">
          {report.execution.reason.replaceAll("_", " ")}
        </span>
      ) : null}
      {pending ? (
        <span className="text-muted-foreground text-xs">{requested} requested…</span>
      ) : null}
      <StreamBadge status={stream} />

      <div className="flex gap-2">
        {status === "running" ? (
          <Button size="sm" variant="secondary" disabled={control.isPending || pending}
            onClick={() => control.mutate("pause")}>
            Pause
          </Button>
        ) : null}
        {status === "paused" ? (
          <Button size="sm" disabled={control.isPending || pending} onClick={() => control.mutate("resume")}>
            Resume
          </Button>
        ) : null}
        {ACTIVE.has(status) ? (
          <Button size="sm" variant="destructive" disabled={control.isPending || requested === "cancelled"}
            onClick={() => control.mutate("cancel")}>
            Cancel
          </Button>
        ) : null}
      </div>

      <Badge variant="outline" className="font-mono" data-testid="cost-badge"
        title="Billable tokens reached a provider; cache replays are free. Cost is notional (paid-tier prices).">
        {(live?.billable_tokens ?? cost.data?.billable_tokens ?? 0).toLocaleString()} tokens
        {" · "}
        {live?.calls ?? cost.data?.calls ?? 0} calls
        {cost.data ? ` · $${cost.data.notional_cost_usd.toFixed(4)}` : ""}
      </Badge>
      {cost.data?.budget.exhausted ? <Badge variant="destructive">budget exhausted</Badge> : null}

      {control.error ? (
        <span className="text-destructive text-sm">
          {control.error instanceof ApiError ? control.error.message : String(control.error)}
        </span>
      ) : null}
    </section>
  );
}

function StreamBadge({ status }: { status: StreamStatus }) {
  const label: Record<StreamStatus, string> = {
    connecting: "connecting",
    live: "live",
    reconnecting: "reconnecting…",
    done: "stream complete",
    closed: "stream closed",
  };
  return (
    <Badge variant={status === "reconnecting" || status === "closed" ? "destructive" : "outline"}>
      {label[status]}
    </Badge>
  );
}

/** A run seeded with memories from an earlier run cannot be a clean A/B arm (7.7). */
export function InheritedMemoryWarning() {
  return (
    <div role="alert" className="border-destructive/60 bg-destructive/10 rounded-md border p-3 text-sm">
      <strong>Inherited memory.</strong> This run started with memories carried from an earlier
      run, so its agents did not start from the same knowledge as a fresh run. Do not use it as
      either side of a clean A/B comparison.
    </div>
  );
}
