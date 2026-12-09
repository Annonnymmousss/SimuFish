"use client";

/**
 * The live run viewer: one stream, three views (feed, metrics, timeline), plus
 * controls. Keyed by run ID so switching runs starts a fresh stream and state.
 */
import { use } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ApiError, api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { RunFeed } from "@/features/runs/run-feed";
import { RunMetricsChart, RunTimelineChart } from "@/features/runs/run-charts";
import {
  InheritedMemoryWarning,
  RunControls,
  useRunReport,
} from "@/features/runs/run-controls";
import { useRunStream } from "@/features/runs/use-run-stream";

export default function RunPage({ params, searchParams }: PageProps<"/runs/[id]">) {
  const { id } = use(params);
  const { group } = use(searchParams);
  return <RunViewer key={id} id={id} group={typeof group === "string" ? group : undefined} />;
}

function RunViewer({ id, group }: { id: string; group?: string }) {
  const { records, status } = useRunStream(id);
  const report = useRunReport(id, records);

  if (report.isPending) return <Skeleton className="h-96 w-full" />;
  if (report.error) {
    return (
      <p className="text-destructive text-sm">
        {report.error instanceof ApiError ? `${report.error.code}: ${report.error.message}` : String(report.error)}
      </p>
    );
  }
  const run = report.data;

  return (
    <div className="space-y-6">
      <section className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">Run</h1>
        <p className="text-muted-foreground flex flex-wrap gap-x-4 gap-y-1 text-xs">
          <code>{id}</code>
          <span>
            {run.execution.halting.max_rounds} rounds max · seed {run.run.seed} ·{" "}
            {run.execution.scheduler.policy} scheduling
          </span>
          <Link className="underline" href={`/runs/${encodeURIComponent(id)}/config`}>
            Configuration &amp; interviews
          </Link>
          <Link className="underline" href={`/worlds/${encodeURIComponent(run.run.world.id)}`}>
            World
          </Link>
        </p>
      </section>

      {run.execution.carry_memory ? <InheritedMemoryWarning /> : null}
      <RunControls runId={id} report={run} records={records} stream={status} />
      {group ? <Repeats groupId={group} current={id} /> : null}

      <Tabs defaultValue="feed">
        <TabsList>
          <TabsTrigger value="feed">Feed</TabsTrigger>
          <TabsTrigger value="metrics">Metrics</TabsTrigger>
          <TabsTrigger value="timeline">Timeline</TabsTrigger>
        </TabsList>
        <TabsContent value="feed">
          <RunFeed runId={id} records={records} />
        </TabsContent>
        <TabsContent value="metrics">
          <RunMetricsChart records={records} />
        </TabsContent>
        <TabsContent value="timeline">
          <RunTimelineChart records={records} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

/** The paired repeats launched together with this run. */
function Repeats({ groupId, current }: { groupId: string; current: string }) {
  const repeats = useQuery({
    queryKey: queryKeys.repeats(groupId),
    queryFn: () => api.getRepeats(groupId),
  });
  if (!repeats.data) return null;
  const members = repeats.data.group.members;
  if (members.length < 2) return null;
  return (
    <nav className="flex flex-wrap items-center gap-3 text-sm" aria-label="Paired repeats">
      <span className="text-muted-foreground">Paired repeats:</span>
      {members.map((member, index) => (
        <Link
          key={member.run_id}
          href={`/runs/${encodeURIComponent(member.run_id)}?group=${encodeURIComponent(groupId)}`}
          className={member.run_id === current ? "font-semibold underline" : "underline"}
        >
          #{index + 1} (seed {member.seed})
        </Link>
      ))}
    </nav>
  );
}
