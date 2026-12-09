"use client";

import Link from "next/link";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import type { DivergenceReport } from "@/lib/api";

const TITLES: Record<DivergenceReport["interpretation"], string> = {
  intervention_divergence: "The treatment diverged from the control",
  within_observed_noise: "No difference beyond A-vs-A noise",
  baseline_instability: "Baseline instability: identical configurations diverged",
};

/** The detector's verdict, its onset round and the receipts behind it. */
export function DivergenceCallout({ report }: { report: DivergenceReport }) {
  const { detection } = report;
  const confirmed = detection.rounds.find((r) => r.round_number === detection.confirmed_round);
  const diverged = report.interpretation !== "within_observed_noise";
  const isolated = detection.rounds.filter((r) => r.breaches.length).map((r) => r.round_number);
  return (
    <Alert
      role="status"
      variant={report.interpretation === "baseline_instability" ? "destructive" : "default"}
      data-testid="divergence"
    >
      <AlertTitle className="text-base">{TITLES[report.interpretation]}</AlertTitle>
      <AlertDescription className="space-y-2">
        {diverged ? (
          <p>
            First outside the band at round <strong>{detection.first_round}</strong>, confirmed at round{" "}
            <strong>{detection.confirmed_round}</strong>.
          </p>
        ) : isolated.length ? (
          <p>
            Outside the band only at round{isolated.length === 1 ? "" : "s"} {isolated.join(", ")}, never in the same
            metric and direction for two consecutive rounds, so the rule does not count it as divergence. A longer run
            would show whether it persists.
          </p>
        ) : (
          <p>Every paired delta stayed inside the calibration&apos;s band in every round.</p>
        )}
        {detection.sustained_metrics.length ? (
          <p className="flex flex-wrap items-center gap-1.5">
            Sustained:
            {detection.sustained_metrics.map((metric) => (
              <Badge key={metric} variant="secondary">
                {metric}
              </Badge>
            ))}
          </p>
        ) : null}
        {confirmed?.breaches.length ? (
          <ul className="space-y-0.5 text-xs" aria-label="Breaches at the confirmed round">
            {confirmed.breaches.map((breach) => (
              <li key={breach.metric}>
                <code>{breach.metric}</code> {breach.direction} by {Number(breach.delta).toPrecision(3)} (band{" "}
                {Number(breach.lower).toPrecision(3)} to {Number(breach.upper).toPrecision(3)})
              </li>
            ))}
          </ul>
        ) : null}
        {report.evidence.length ? (
          <details className="text-xs">
            <summary className="cursor-pointer">
              Onset receipts ({report.evidence.length} run-rounds: what each condition did when it diverged)
            </summary>
            <ul className="mt-2 space-y-1">
              {report.evidence.map((evidence) => (
                <li key={`${evidence.run_id}:${evidence.round_number}`}>
                  <Badge variant="outline">{evidence.condition}</Badge> seed {evidence.seed} · round{" "}
                  {evidence.round_number} · {evidence.actions.filter((a) => a.accepted).length} accepted actions,{" "}
                  {evidence.events.length} events ·{" "}
                  <Link className="underline" href={`/runs/${encodeURIComponent(evidence.run_id)}`}>
                    open run
                  </Link>
                </li>
              ))}
            </ul>
          </details>
        ) : null}
        <p className="text-muted-foreground text-xs">
          Rule: {report.rule} {report.caveat}
        </p>
      </AlertDescription>
    </Alert>
  );
}
