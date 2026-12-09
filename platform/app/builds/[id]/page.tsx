"use client";

/**
 * Reviewing a draft world: the three tables, the graph findings, and the two
 * answers the suspended build is waiting for.
 *
 * Approving here resumes the LangGraph interrupt *and* creates the world, which
 * is why this page redirects to the world it made rather than back to itself.
 */
import { use, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api";
import {
  GraphFindings,
  WorldTables,
  hasEdits,
  toEdits,
  useDraftEdits,
} from "@/features/worlds/world-tables";
import { useBuild, useReviewBuild } from "@/features/worlds/use-worlds";
import { WorldGraph } from "@/features/worlds/world-graph";

export default function BuildPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const build = useBuild(id);
  const review = useReviewBuild(id);
  const editor = useDraftEdits();
  const [by, setBy] = useState("reviewer");

  if (build.isPending) return <Skeleton className="h-64 w-full" />;
  if (build.error) return <p className="text-destructive text-sm">{String(build.error)}</p>;

  const draft = build.data;
  const waiting = draft.status === "awaiting_approval";

  async function answer(decision: "approve" | "revise") {
    const result = await review.mutateAsync({
      decision,
      by,
      note: "",
      edits: toEdits(editor.edits),
    });
    editor.reset();
    if (result.world_id) router.push(`/worlds/${result.world_id}`);
  }

  return (
    <div className="space-y-6">
      <section className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Review the draft world</h1>
        <p className="text-muted-foreground text-sm">
          Build <code className="text-xs">{id}</code> · <Badge>{draft.status}</Badge>
          {draft.pending_review ? ` · round ${draft.pending_review.revision}` : null}
        </p>
      </section>

      {draft.rejected.length > 0 ? (
        <ul className="border-destructive/50 space-y-1 rounded-md border p-3 text-sm">
          {draft.rejected.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      ) : null}

      {draft.uncited.length > 0 ? (
        <p className="text-muted-foreground text-sm">
          Dropped for having no quote in the sources: {draft.uncited.join(", ")}
        </p>
      ) : null}

      <GraphFindings graph={draft.graph} />
      <WorldGraph world={draft} />
      {draft.diversity ? <p className="text-muted-foreground text-sm">
        Population: {draft.agent_profiles.length} personas · {draft.diversity.conflicting_goals ? "opposing price goals present" : "goal conflict needs review"}
        {draft.population_config ? ` · seed ${draft.population_config.seed}` : ""}.
        {" "}Keep opposing price goals on different personas when editing.
      </p> : null}
      <WorldTables world={draft} editor={waiting ? editor : undefined} />

      {draft.merges.length > 0 ? (
        <section className="space-y-1">
          <h2 className="text-sm font-medium">Merged during resolution</h2>
          <ul className="text-muted-foreground space-y-1 text-sm">
            {draft.merges.map((merge) => (
              <li key={merge.survivor}>
                <strong>{merge.survivor}</strong> ← {merge.folded.map((e) => e.name).join(", ")}{" "}
                <Badge variant="secondary">
                  {merge.rule}
                  {merge.similarity !== null ? ` ${merge.similarity}` : ""}
                </Badge>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {waiting ? (
        <section className="flex flex-wrap items-center gap-3 border-t pt-4">
          <input
            aria-label="Your name"
            className="border-input h-9 rounded-md border px-3 text-sm"
            value={by}
            onChange={(event) => setBy(event.target.value)}
          />
          <Button onClick={() => answer("approve")} disabled={review.isPending}>
            Approve
          </Button>
          <Button
            variant="secondary"
            onClick={() => answer("revise")}
            disabled={review.isPending || !hasEdits(editor.edits)}
          >
            Apply edits and review again
          </Button>
          {review.error ? (
            <span className="text-destructive text-sm">
              {review.error instanceof ApiError ? review.error.message : String(review.error)}
            </span>
          ) : null}
        </section>
      ) : (
        <p className="text-muted-foreground text-sm">
          This build is {draft.status}.{" "}
          {draft.world_id ? <Link href={`/worlds/${draft.world_id}`}>See the world</Link> : null}
        </p>
      )}
    </div>
  );
}
