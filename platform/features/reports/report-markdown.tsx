"use client";

/**
 * The backend's rendered Markdown, displayed with react-markdown. The server
 * owns the wording and the citation targets (`render_report`); here internal
 * links become client-side navigation and the claim-kind labels become badges.
 * Raw HTML is never rendered: react-markdown ignores it unless told otherwise.
 */
import Link from "next/link";
import type { ReactNode } from "react";
import Markdown, { type Components } from "react-markdown";
import { Badge } from "@/components/ui/badge";
import type { StoredReport } from "@/lib/api";

type Report = StoredReport["report"];
type Kind = Report["sections"][number]["claims"][number]["kind"];

export function ClaimKindBadge({ kind }: { kind: Kind }) {
  if (kind === "speculation") {
    return (
      <Badge variant="destructive" data-kind={kind}>
        Speculation · treat as uncertain
      </Badge>
    );
  }
  return (
    <Badge variant={kind === "fact" ? "secondary" : "outline"} data-kind={kind}>
      {kind === "fact" ? "Fact" : "Inference"}
    </Badge>
  );
}

export function GroundednessBadge({ report }: { report: Report }) {
  const score = report.groundedness_score;
  if (!report.verified || score == null) {
    return (
      <Badge variant="outline" data-testid="groundedness">
        Unverified · no groundedness score
      </Badge>
    );
  }
  return (
    <Badge variant={score >= 0.8 ? "default" : score >= 0.5 ? "secondary" : "destructive"} data-testid="groundedness">
      Groundedness {score.toFixed(2)}
    </Badge>
  );
}

const KINDS: Record<string, Kind> = { Fact: "fact", Inference: "inference", Speculation: "speculation" };

function text(children: ReactNode): string {
  return typeof children === "string" ? children : Array.isArray(children) ? children.map(text).join("") : "";
}

const components: Components = {
  h1: () => null, // The page already has its title.
  h2: ({ children }) => <h2 className="mt-6 mb-2 text-lg font-semibold">{children}</h2>,
  p: ({ children }) => <p className="my-2 text-sm leading-6">{children}</p>,
  ul: ({ children }) => <ul className="my-2 space-y-2">{children}</ul>,
  li: ({ children }) => <li className="rounded-md border p-3 text-sm leading-6">{children}</li>,
  strong: ({ children }) => {
    const kind = KINDS[text(children)];
    return kind ? <ClaimKindBadge kind={kind} /> : <strong>{children}</strong>;
  },
  a: ({ href, children }) =>
    href?.startsWith("/") ? (
      <Link href={href} className="break-all underline">
        {children}
      </Link>
    ) : (
      <a href={href} className="break-all underline" rel="noreferrer noopener" target="_blank">
        {children}
      </a>
    ),
};

export function ReportMarkdown({ markdown }: { markdown: string }) {
  return (
    <article className="max-w-3xl" data-testid="report-markdown">
      <Markdown components={components}>{markdown}</Markdown>
    </article>
  );
}
