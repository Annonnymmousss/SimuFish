"use client";

import { use } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

export default function ReportPage({ params }: {
  params: Promise<{ id: string; reportId: string }>;
}) {
  const { id, reportId } = use(params);
  const stored = useQuery({
    queryKey: ["stored-report", id, reportId],
    queryFn: () => api.getReport(id, reportId),
    retry: false,
  });
  const report = stored.data?.report;
  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">Simulation report</h1>
      {stored.isPending ? <p role="status">Loading stored report…</p> : null}
      {stored.error ? <p role="alert">{stored.error.message}</p> : null}
      {report ? <>
        <p role="status">
          Verification: {report.verification_status}. Groundedness: {report.groundedness_score == null
            ? "unavailable" : report.groundedness_score.toFixed(3)}.
        </p>
        <p className="text-muted-foreground text-sm">
          Supported claims divided by all submitted claims, including dropped claims.
          Confidence is the author’s estimate. Verification does not establish real-world validity.
        </p>
        {report.sections.map((section) => (
          <section key={section.name} className="space-y-3 border-t pt-4">
            <h2 className="text-lg font-semibold">{section.name.replaceAll("_", " ")}</h2>
            {section.claims.map((claim, index) => (
              <article className="space-y-2 rounded border p-3" key={index}>
                <span className="inline-block rounded border px-2 py-1 text-xs font-semibold"
                  data-kind={claim.kind}>
                  {claim.kind === "speculation" ? "Speculation — treat as uncertain" : claim.kind}
                </span>
                <p>{claim.text}</p>
                <p className="text-muted-foreground text-sm">
                  Round {claim.round} · Author confidence {claim.confidence.toFixed(2)}
                </p>
                <p className="flex flex-wrap gap-3 text-sm">
                  {claim.citations.map((eventId) => {
                    const refs = report.citation_sources?.filter((ref) => ref.event_id === eventId) ?? [];
                    return refs.length === 1 ? (
                      <Link className="break-all underline" key={eventId}
                        href={`/runs/${refs[0].run_id}/events?event_id=${encodeURIComponent(eventId)}`}>
                        [e:{eventId}]
                      </Link>
                    ) : <span key={eventId}>[e:{eventId}] (unresolved)</span>;
                  })}
                </p>
              </article>
            ))}
            {section.abstention ? <p>Evidence limits: {section.abstention}</p> : null}
          </section>
        ))}
        <details className="space-y-3 border-t pt-4">
          <summary className="cursor-pointer">Verification audit ({report.reviews?.length ?? 0} submitted claims)</summary>
          {report.reviews?.map((review) => (
            <article className="space-y-1 rounded border p-3 text-sm" key={`${review.section}:${review.index}`}>
              <p>{review.verdict} · {review.disposition}</p>
              <p>{review.original.text}</p>
              <p>{review.reason}</p>
              {review.critic_family ? <p>Critic family: {review.critic_family}</p> : null}
            </article>
          ))}
        </details>
        <p className="text-muted-foreground text-sm">{report.caveat}</p>
      </> : null}
    </div>
  );
}
