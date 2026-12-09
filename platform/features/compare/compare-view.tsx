"use client";

/**
 * Control vs treatment, judged against an A-vs-A calibration. The page
 * reads three repeat groups — control, a treatment paired with it, and a
 * same-configuration calibration paired with it — and the divergence report the
 * backend computes from them. Nothing statistical is computed here.
 */
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { RunFeed } from "@/features/runs/run-feed";
import { useRunStream } from "@/features/runs/use-run-stream";
import { GenerateReportButton } from "@/features/reports/generate-report";
import { api, type RepeatResults } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { DeltaChart } from "./delta-chart";
import { DivergenceCallout } from "./divergence-callout";

export type CompareParams = { control?: string; treatment?: string; calibration?: string };

export function compareHref({ control, treatment, calibration }: CompareParams) {
  const query = new URLSearchParams();
  if (control) query.set("control", control);
  if (treatment) query.set("treatment", treatment);
  if (calibration) query.set("calibration", calibration);
  return `/compare?${query}`;
}

function useGroup(id: string | undefined) {
  return useQuery({
    queryKey: queryKeys.repeats(id ?? ""),
    queryFn: () => api.getRepeats(id!),
    enabled: Boolean(id),
    // Members run in the background; poll until every one has finished.
    refetchInterval: (query) => (query.state.data?.complete === false && !hasStopped(query.state.data) ? 3000 : false),
  });
}

function hasStopped(results: RepeatResults) {
  // Paused, stopped or cancelled runs will not finish by themselves.
  return results.statuses.some((s) => ["paused", "stopped", "cancelled"].includes(s.status));
}

export function CompareView(params: CompareParams) {
  if (!params.control) return <ChooseControl />;
  if (!params.treatment || !params.calibration) return <LaunchConditions control={params.control} />;
  return <Comparison control={params.control} treatment={params.treatment} calibration={params.calibration} />;
}

function ChooseControl() {
  const router = useRouter();
  const [group, setGroup] = useState("");
  return (
    <form
      className="max-w-xl space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        router.push(compareHref({ control: group.trim() }));
      }}
    >
      <p className="text-muted-foreground text-sm">
        Comparisons start from a control group: the paired repeats a run was launched with. Open a run launched from a
        world and use its <em>Compare conditions</em> link, or paste its repeat group ID.
      </p>
      <label className="block text-sm">
        Control repeat group ID
        <input required value={group} onChange={(e) => setGroup(e.target.value)} className="mt-1 block w-full rounded border p-2" />
      </label>
      <Button type="submit" disabled={!group.trim()}>
        Continue
      </Button>
    </form>
  );
}

function LaunchConditions({ control }: { control: string }) {
  const router = useRouter();
  const group = useGroup(control);
  const first = group.data?.group.members[0]?.run_id;
  const run = useQuery({ queryKey: queryKeys.run(first ?? ""), queryFn: () => api.getRun(first!), enabled: Boolean(first) });
  const agents = run.data?.run.world.agent_profiles.map((p) => p.agent_id) ?? [];
  const [agent, setAgent] = useState("");
  const [question, setQuestion] = useState("");
  const target = agent || agents[0] || "";
  const launch = useMutation({
    mutationFn: async () => {
      // Calibration first: it is the same configuration, so it can never be rejected
      // for the intervention's sake and leave a treatment without its noise band.
      const calibration = await api.pairCondition(control, {});
      const treatment = await api.pairCondition(control, { [target]: question.trim() });
      return { calibration: calibration.group_id, treatment: treatment.group_id };
    },
    onSuccess: (ids) => router.replace(compareHref({ control, ...ids })),
  });

  if (group.error) return <p role="alert" className="text-destructive text-sm">{group.error.message}</p>;
  if (!group.data || !run.data) return <Skeleton className="h-64 w-full" />;
  if (group.data.group.paired_with) {
    return (
      <p className="text-sm">
        This group is itself paired with{" "}
        <Link className="underline" href={compareHref({ control: group.data.group.paired_with })}>
          another control
        </Link>
        ; compare from the control.
      </p>
    );
  }
  const members = group.data.group.members.length;
  return (
    <Card className="max-w-2xl">
      <CardHeader>
        <CardTitle>Launch a paired comparison</CardTitle>
        <CardDescription>
          Two new groups copy the control&apos;s exact configuration and seeds ({members} repeat{members === 1 ? "" : "s"},{" "}
          {run.data.execution.halting.max_rounds} rounds). The <strong>treatment</strong> adds one question to one agent; the{" "}
          <strong>calibration</strong> changes nothing, so its differences from the control measure run-to-run noise.
          {members < 2 ? " The control has one repeat; at least two are needed to estimate spread." : null}
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            launch.mutate();
          }}
        >
          <label className="block text-sm">
            Agent
            <select
              className="bg-background mt-1 block rounded border p-2"
              value={target}
              onChange={(e) => setAgent(e.target.value)}
            >
              {agents.map((name) => (
                <option key={name}>{name}</option>
              ))}
            </select>
          </label>
          <label className="block text-sm">
            Intervention: a question this agent is asked every round
            <Textarea
              required
              maxLength={2000}
              className="mt-1"
              value={question}
              placeholder="e.g. Should you raise the product price?"
              onChange={(e) => setQuestion(e.target.value)}
            />
          </label>
          <p className="text-muted-foreground text-xs">
            Declared change: <code>/options/questions/{target}</code>. Launches {members * 2} runs.
          </p>
          <Button type="submit" disabled={!question.trim() || !target || launch.isPending}>
            {launch.isPending ? "Launching…" : "Launch treatment and calibration"}
          </Button>
          {launch.error ? <p role="alert" className="text-destructive text-sm">{launch.error.message}</p> : null}
        </form>
      </CardContent>
    </Card>
  );
}

function Comparison({ control, treatment, calibration }: Required<CompareParams>) {
  const groups = { control: useGroup(control), treatment: useGroup(treatment), calibration: useGroup(calibration) };
  const ready = Boolean(groups.treatment.data?.comparison_ready && groups.calibration.data?.comparison_ready);
  const divergence = useQuery({
    queryKey: queryKeys.divergence(treatment, calibration),
    queryFn: () => api.getDivergence(treatment, calibration),
    enabled: ready,
  });
  const error = groups.control.error ?? groups.treatment.error ?? groups.calibration.error ?? divergence.error;
  if (error) return <p role="alert" className="text-destructive text-sm">{error.message}</p>;
  if (!groups.control.data || !groups.treatment.data || !groups.calibration.data) return <Skeleton className="h-96 w-full" />;
  const data = { control: groups.control.data, treatment: groups.treatment.data, calibration: groups.calibration.data };
  const declared = data.treatment.group.declared_paths;
  const waiting = [...data.treatment.issues, ...data.calibration.issues];

  return (
    <div className="space-y-6">
      <section className="grid gap-3 sm:grid-cols-3" aria-label="Conditions">
        {(["control", "treatment", "calibration"] as const).map((name) => (
          <ConditionCard key={name} name={name} groupId={{ control, treatment, calibration }[name]} results={data[name]} />
        ))}
      </section>
      {declared.length ? (
        <p className="text-sm">
          Intervention: {declared.map((path) => <code key={path} className="mr-2">{path}</code>)}
        </p>
      ) : null}

      {divergence.data ? (
        <DivergenceCallout report={divergence.data} />
      ) : (
        <div role="status" className="text-muted-foreground rounded-md border p-4 text-sm">
          {ready ? "Computing divergence…" : "The verdict appears once every run in all three groups has completed."}
          {waiting.length ? (
            <ul className="mt-2 list-inside list-disc text-xs">
              {[...new Set(waiting)].slice(0, 8).map((issue) => (
                <li key={issue}>{issue}</li>
              ))}
            </ul>
          ) : null}
        </div>
      )}

      <Tabs defaultValue="deltas">
        <TabsList>
          <TabsTrigger value="deltas">Metric deltas</TabsTrigger>
          <TabsTrigger value="feeds">Side-by-side feeds</TabsTrigger>
        </TabsList>
        <TabsContent value="deltas">
          <DeltaChart
            treatment={data.treatment}
            calibration={data.calibration}
            sustained={divergence.data?.detection.sustained_metrics ?? []}
          />
        </TabsContent>
        <TabsContent value="feeds">
          <SideBySide control={data.control} treatment={data.treatment} />
        </TabsContent>
      </Tabs>

      <section className="space-y-2 border-t pt-4">
        <h2 className="font-medium">Report</h2>
        {divergence.data ? (
          <GenerateReportButton
            runId={data.treatment.group.members[0].run_id}
            body={{ comparison_group_id: treatment, calibration_group_id: calibration }}
            label="Generate comparison report"
          />
        ) : (
          <p className="text-muted-foreground text-sm">A comparison report needs the divergence verdict first.</p>
        )}
      </section>
    </div>
  );
}

function ConditionCard({ name, groupId, results }: { name: string; groupId: string; results: RepeatResults }) {
  const done = results.statuses.filter((s) => s.status === "completed").length;
  return (
    <Card size="sm">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 capitalize">
          {name} <Badge variant="outline">{results.group.kind}</Badge>
        </CardTitle>
        <CardDescription>
          {done}/{results.statuses.length} completed
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-wrap gap-2 text-xs">
        {results.group.members.map((member, index) => (
          <Link
            key={member.run_id}
            className="underline"
            href={`/runs/${encodeURIComponent(member.run_id)}?group=${encodeURIComponent(groupId)}`}
          >
            #{index + 1} {results.statuses[index]?.status}
          </Link>
        ))}
      </CardContent>
    </Card>
  );
}

/** One seed's control and treatment runs, each on its own stream. */
function SideBySide({ control, treatment }: { control: RepeatResults; treatment: RepeatResults }) {
  const [pair, setPair] = useState(0);
  const seeds = control.group.members.map((m) => m.seed);
  const left = control.group.members[pair];
  const right = treatment.group.members[pair];
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-1.5 text-sm" role="group" aria-label="Seed">
        <span className="text-muted-foreground mr-1">Seed:</span>
        {seeds.map((seed, index) => (
          <Button key={seed} size="xs" variant={index === pair ? "default" : "outline"} aria-pressed={index === pair} onClick={() => setPair(index)}>
            {seed}
          </Button>
        ))}
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <PairFeed key={left.run_id} label="Control" runId={left.run_id} />
        <PairFeed key={right.run_id} label="Treatment" runId={right.run_id} />
      </div>
    </div>
  );
}

function PairFeed({ label, runId }: { label: string; runId: string }) {
  const { records, status } = useRunStream(runId);
  return (
    <section className="min-w-0 space-y-2" aria-label={`${label} feed`}>
      <h3 className="flex items-center gap-2 text-sm font-medium">
        {label}
        <Badge variant="outline">{status}</Badge>
        <Link className="text-muted-foreground text-xs underline" href={`/runs/${encodeURIComponent(runId)}`}>
          open run
        </Link>
      </h3>
      <RunFeed runId={runId} records={records} />
    </section>
  );
}
