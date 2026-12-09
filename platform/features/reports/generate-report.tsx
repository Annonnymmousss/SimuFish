"use client";

import { useRouter } from "next/navigation";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { api, type GenerateReport } from "@/lib/api";

/**
 * Draft, verify and store a report, then open it. Generation makes one Analyst
 * call per section and tool step plus one critic call per claim, so it spends
 * provider quota and takes a while; the button says so before it is pressed.
 */
export function GenerateReportButton({
  runId,
  body = {},
  label = "Generate report",
}: {
  runId: string;
  body?: Omit<GenerateReport, "draft_only">;
  label?: string;
}) {
  const router = useRouter();
  const generate = useMutation({
    mutationFn: () => api.generateReport(runId, { ...body, draft_only: false }),
    onSuccess: ({ report }) => {
      if (report.id) router.push(`/runs/${encodeURIComponent(runId)}/reports/${encodeURIComponent(report.id)}`);
    },
  });
  return (
    <div className="space-y-1">
      <Button size="sm" disabled={generate.isPending} onClick={() => generate.mutate()}>
        {generate.isPending ? "Drafting and verifying…" : label}
      </Button>
      <p className="text-muted-foreground text-xs">
        Six Analyst sections, then a separate critic checks every claim against its cited events. Uses model quota;
        usually under a minute.
      </p>
      {generate.error ? (
        <p role="alert" className="text-destructive text-sm">
          {generate.error.message}
        </p>
      ) : null}
    </div>
  );
}
