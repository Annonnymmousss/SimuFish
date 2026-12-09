"use client";

/**
 * The live run viewer: one stream, three views (feed, metrics, timeline), plus
 * controls. Keyed by run ID so switching runs starts a fresh stream and state.
 */
import { use, useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Button } from "@/components/ui/button";
import { ApiError, api, type Deliberation } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { RunFeed } from "@/features/runs/run-feed";
import { RunMetricsChart, RunTimelineChart } from "@/features/runs/run-charts";
import {
  InheritedMemoryWarning,
  RunControls,
  useRunReport,
} from "@/features/runs/run-controls";
import { useRunStream } from "@/features/runs/use-run-stream";
import { AgentDrawer } from "@/features/inspectors/agent-drawer";
import { DecisionDrawer } from "@/features/inspectors/decision-drawer";
import { compareHref } from "@/features/compare/compare-view";
import { GenerateReportButton } from "@/features/reports/generate-report";

export default function RunPage({ params, searchParams }: PageProps<"/runs/[id]">) {
  const { id } = use(params);
  const { group } = use(searchParams);
  return <RunViewer key={id} id={id} group={typeof group === "string" ? group : undefined} />;
}

function RunViewer({ id, group }: { id: string; group?: string }) {
  const { records, status } = useRunStream(id);
  const report = useRunReport(id, records);
  // One drawer at a time: opening an agent from a decision replaces it.
  const [agent, setAgent] = useState<string | null>(null);
  const [decision, setDecision] = useState<Deliberation | null>(null);
  const openAgent = (name: string) => {
    setDecision(null);
    setAgent(name);
  };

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
      {run.execution.status === "completed" ? (
        <details className="text-sm">
          <summary className="cursor-pointer">Report on this run</summary>
          <div className="pt-2">
            <GenerateReportButton runId={id} />
          </div>
        </details>
      ) : null}
      <nav className="flex flex-wrap items-center gap-1.5 text-sm" aria-label="Agents">
        <span className="text-muted-foreground mr-1">Agents:</span>
        {run.run.world.agent_profiles.map((profile) => (
          <Button key={profile.agent_id} size="xs" variant="outline" onClick={() => openAgent(profile.agent_id)}>
            {profile.agent_id}
          </Button>
        ))}
      </nav>

      <Tabs defaultValue="feed">
        <TabsList>
          <TabsTrigger value="feed">Feed</TabsTrigger>
          <TabsTrigger value="metrics">Metrics</TabsTrigger>
          <TabsTrigger value="timeline">Timeline</TabsTrigger>
        </TabsList>
        <TabsContent value="feed">
          <RunFeed runId={id} records={records} onAgent={openAgent} onDecision={setDecision} />
        </TabsContent>
        <TabsContent value="metrics">
          <RunMetricsChart records={records} />
        </TabsContent>
        <TabsContent value="timeline">
          <RunTimelineChart records={records} />
        </TabsContent>
      </Tabs>
      <AgentDrawer runId={id} agent={agent} onClose={() => setAgent(null)} />
      <DecisionDrawer
        runId={id}
        decision={decision}
        onClose={() => setDecision(null)}
        onAgent={openAgent}
      />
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
  const { members, paired_with: control } = repeats.data.group;
  return (
    <nav className="flex flex-wrap items-center gap-3 text-sm" aria-label="Paired repeats">
      {members.length > 1 ? <span className="text-muted-foreground">Paired repeats:</span> : null}
      {members.length > 1
        ? members.map((member, index) => (
            <Link
              key={member.run_id}
              href={`/runs/${encodeURIComponent(member.run_id)}?group=${encodeURIComponent(groupId)}`}
              className={member.run_id === current ? "font-semibold underline" : "underline"}
            >
              #{index + 1} (seed {member.seed})
            </Link>
          ))
        : null}
      <Link className="font-medium underline" href={compareHref({ control: control ?? groupId })}>
        Compare conditions →
      </Link>
    </nav>
  );
}
