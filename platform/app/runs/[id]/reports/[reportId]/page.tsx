"use client";

import { use } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ClaimKindBadge, GroundednessBadge, ReportMarkdown } from "@/features/reports/report-markdown";
import { api, type StoredReport } from "@/lib/api";

type Report = StoredReport["report"];
type Claim = Report["sections"][number]["claims"][number];

export default function ReportPage({ params }: {
  params: Promise<{ id: string; reportId: string }>;
}) {
  const { id, reportId } = use(params);
  const stored = useQuery({
    queryKey: ["stored-report", id, reportId],
    queryFn: () => api.getReport(id, reportId),
    retry: false,
  });
  if (stored.isPending) return <Skeleton className="h-96 w-full" />;
  if (stored.error) return <p role="alert" className="text-destructive text-sm">{stored.error.message}</p>;
  const { report, markdown } = stored.data;
  const interviews = interviewTargets(report, id);
  return (
    <div className="space-y-6">
      <Link href={`/runs/${encodeURIComponent(id)}`} className="text-muted-foreground text-sm hover:underline">
        ← Run viewer
      </Link>
      <header className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">Simulation report</h1>
        <p className="flex flex-wrap items-center gap-2 text-sm" role="status">
          <GroundednessBadge report={report} />
          <span className="text-muted-foreground">
            Verification {report.verification_status} · observed through round {report.as_of_round} ·{" "}
            {report.run_ids.length} run{report.run_ids.length === 1 ? "" : "s"}
          </span>
        </p>
        <p className="text-muted-foreground text-xs">
          Groundedness is supported claims divided by all submitted claims, dropped ones included, as judged by a
          separate critic against the cited events. Confidence is the author&apos;s own estimate. Neither establishes
          real-world validity.
        </p>
        {interviews.length ? (
          <nav className="flex flex-wrap items-center gap-2 text-sm" aria-label="Interview agents">
            <span className="text-muted-foreground">Ask the agents the report is about:</span>
            {interviews.map(({ runId, agent, round }) => (
              <Link
                key={`${runId}:${agent}`}
                className="underline"
                href={`/runs/${encodeURIComponent(runId)}/agents/${encodeURIComponent(agent)}?round=${round}`}
              >
                {agent}
              </Link>
            ))}
          </nav>
        ) : null}
      </header>

      <Tabs defaultValue="report">
        <TabsList>
          <TabsTrigger value="report">Report</TabsTrigger>
          <TabsTrigger value="claims">Claims</TabsTrigger>
          <TabsTrigger value="audit">Verification audit ({report.reviews?.length ?? 0})</TabsTrigger>
        </TabsList>
        <TabsContent value="report">
          <ReportMarkdown markdown={markdown} />
        </TabsContent>
        <TabsContent value="claims" className="space-y-6">
          {report.sections.map((section) => (
            <section key={section.name} className="space-y-3">
              <h2 className="text-lg font-semibold capitalize">{section.name.replaceAll("_", " ")}</h2>
              {section.claims.map((claim, index) => (
                <ClaimCard key={index} claim={claim} report={report} runId={id} />
              ))}
              {section.abstention ? (
                <p className="text-muted-foreground text-sm">Evidence limits: {section.abstention}</p>
              ) : null}
              {!section.claims.length && !section.abstention ? (
                <p className="text-muted-foreground text-sm">No claims survived verification.</p>
              ) : null}
            </section>
          ))}
        </TabsContent>
        <TabsContent value="audit" className="space-y-3">
          {report.reviews?.map((review) => (
            <article className="space-y-1 rounded-md border p-3 text-sm" key={`${review.section}:${review.index}`}>
              <p className="flex flex-wrap items-center gap-2">
                <Badge variant={review.verdict === "supported" ? "secondary" : "destructive"}>{review.verdict}</Badge>
                <Badge variant="outline">{review.disposition}</Badge>
                <span className="text-muted-foreground text-xs">{review.section.replaceAll("_", " ")}</span>
              </p>
              <p>{review.original.text}</p>
              <p className="text-muted-foreground">{review.reason}</p>
              {review.critic_family ? (
                <p className="text-muted-foreground text-xs">Critic family: {review.critic_family}</p>
              ) : null}
            </article>
          ))}
        </TabsContent>
      </Tabs>
      <p className="text-muted-foreground text-sm">{report.caveat}</p>
    </div>
  );
}

function sourceRun(report: Report, eventId: string): string | null {
  const refs = report.citation_sources?.filter((ref) => ref.event_id === eventId) ?? [];
  return refs.length === 1 ? refs[0].run_id : null;
}

/** Each actor a claim is about, in the run its first resolved citation came from. */
function interviewTargets(report: Report, fallback: string) {
  const targets = new Map<string, { runId: string; agent: string; round: number }>();
  for (const section of report.sections) {
    for (const claim of section.claims) {
      if (!claim.actor_id) continue;
      const runId = claim.citations.map((c) => sourceRun(report, c)).find(Boolean) ?? fallback;
      const key = `${runId}:${claim.actor_id}`;
      const round = Math.max(claim.round, targets.get(key)?.round ?? 0);
      targets.set(key, { runId, agent: claim.actor_id, round });
    }
  }
  return [...targets.values()];
}

function ClaimCard({ claim, report, runId }: { claim: Claim; report: Report; runId: string }) {
  const chatRun = claim.citations.map((c) => sourceRun(report, c)).find(Boolean) ?? runId;
  return (
    <article className="space-y-2 rounded-md border p-3">
      <p className="flex flex-wrap items-center gap-2 text-xs">
        <ClaimKindBadge kind={claim.kind} />
        <span className="text-muted-foreground">
          Round {claim.round} · author confidence {claim.confidence.toFixed(2)}
        </span>
      </p>
      <p>{claim.text}</p>
      <p className="flex flex-wrap gap-3 text-sm">
        {claim.citations.map((eventId) => {
          const run = sourceRun(report, eventId);
          return run ? (
            <Link
              className="break-all underline"
              key={eventId}
              href={`/runs/${encodeURIComponent(run)}/events?event_id=${encodeURIComponent(eventId)}`}
            >
              [e:{eventId}]
            </Link>
          ) : (
            <span key={eventId}>[e:{eventId}] (unresolved)</span>
          );
        })}
        {claim.actor_id ? (
          <Link
            className="text-muted-foreground underline"
            href={`/runs/${encodeURIComponent(chatRun)}/agents/${encodeURIComponent(claim.actor_id)}?round=${claim.round}`}
          >
            Ask {claim.actor_id} about this →
          </Link>
        ) : null}
      </p>
    </article>
  );
}
