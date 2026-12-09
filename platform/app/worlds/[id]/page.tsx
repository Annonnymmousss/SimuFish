"use client";

/**
 * An approved world, and its edit screen.
 *
 * Saving does not change this page's world: it creates the next version and
 * navigates there. That is the point of the table being editable here at all —
 * a world a run cited cannot move under it.
 */
import { use, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api";
import { WorldTables, hasEdits, toEdits, useDraftEdits } from "@/features/worlds/world-tables";
import { useReviseWorld, useWorld, useWorldVersions } from "@/features/worlds/use-worlds";
import { WorldGraph } from "@/features/worlds/world-graph";
import { LaunchRunForm } from "@/features/runs/launch-run-form";

export default function WorldPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const world = useWorld(id);
  const revise = useReviseWorld(id);
  const versions = useWorldVersions(world.data?.scenario_id);
  const editor = useDraftEdits();
  const [by, setBy] = useState("reviewer");

  if (world.isPending) return <Skeleton className="h-64 w-full" />;
  if (world.error) return <p className="text-destructive text-sm">{String(world.error)}</p>;

  async function save() {
    const next = await revise.mutateAsync({ by, edits: toEdits(editor.edits) });
    editor.reset();
    router.push(`/worlds/${next.id}`);
  }

  return (
    <div className="space-y-6">
      <section className="space-y-1">
        <Link
          href={`/scenarios/${world.data.scenario_id}`}
          className="text-muted-foreground text-sm hover:underline"
        >
          ← Scenario
        </Link>
        <h1 className="text-2xl font-semibold tracking-tight">
          World <Badge>v{world.data.version}</Badge>
        </h1>
        <p className="text-muted-foreground text-sm">
          Approved and immutable. Editing creates the next version; this one stays readable, so
          anything that cited it still means what it meant.
        </p>
      </section>

      {versions.data && versions.data.items.length > 1 ? (
        <nav className="flex flex-wrap gap-2 text-sm">
          {versions.data.items.map((item) => (
            <Link
              key={item.id}
              href={`/worlds/${item.id}`}
              className={item.id === id ? "font-semibold underline" : "text-muted-foreground"}
            >
              v{item.version}
            </Link>
          ))}
        </nav>
      ) : null}

      <LaunchRunForm worldId={id} />

      <WorldGraph world={world.data} />

      <WorldTables world={world.data} editor={editor} />

      <section className="flex flex-wrap items-center gap-3 border-t pt-4">
        <input
          aria-label="Your name"
          className="border-input h-9 rounded-md border px-3 text-sm"
          value={by}
          onChange={(event) => setBy(event.target.value)}
        />
        <Button onClick={save} disabled={revise.isPending || !hasEdits(editor.edits)}>
          Save as v{world.data.version + 1}
        </Button>
        {revise.error ? (
          <span className="text-destructive text-sm">
            {revise.error instanceof ApiError
              ? `${revise.error.message} ${JSON.stringify(revise.error.details)}`
              : String(revise.error)}
          </span>
        ) : null}
      </section>
    </div>
  );
}
