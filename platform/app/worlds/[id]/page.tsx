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
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError } from "@/lib/api";
import { WorldTables, hasEdits, toEdits, useDraftEdits } from "@/features/worlds/world-tables";
import { useReviseWorld, useWorld, useWorldVersions } from "@/features/worlds/use-worlds";
import { ARCHETYPES, WorldGraph } from "@/features/worlds/world-graph";
import { groupColour } from "@/features/graph/force-graph";
import { PageHeader } from "@/features/shell/page-header";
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

  const stats = [
    ["Entities", world.data.entities.length],
    ["Relationships", world.data.relationships.length],
    ["Agents", world.data.agent_profiles.length],
    ["Rules", world.data.rules.length],
  ] as const;

  return (
    <div className="space-y-10">
      <PageHeader
        eyebrow={`World · v${world.data.version}`}
        back={{ href: `/scenarios/${world.data.scenario_id}`, label: "Scenario" }}
        title={`World v${world.data.version}`}
        description="Approved and immutable. Editing creates the next version; this one stays readable, so anything that cited it still means what it meant."
      >
        {versions.data && versions.data.items.length > 1 ? (
          <nav className="flex flex-wrap gap-1.5" aria-label="Versions">
            {versions.data.items.map((item) => (
              <Link
                key={item.id}
                href={`/worlds/${item.id}`}
                className={
                  item.id === id
                    ? "bg-foreground text-background rounded-sm px-2 py-0.5 font-mono text-[11px]"
                    : "text-muted-foreground hover:text-foreground rounded-sm border px-2 py-0.5 font-mono text-[11px]"
                }
              >
                v{item.version}
              </Link>
            ))}
          </nav>
        ) : null}
      </PageHeader>

      <div className="grid gap-6 lg:grid-cols-[minmax(0,1.65fr)_minmax(0,1fr)]">
        <WorldGraph world={world.data} height={640} />
        <aside className="space-y-6">
          <dl className="grid grid-cols-2 overflow-hidden rounded-lg border">
            {stats.map(([label, value], index) => (
              <div
                key={label}
                className={`space-y-1 p-4 ${index % 2 === 0 ? "border-r" : ""} ${index < 2 ? "border-b" : ""}`}
              >
                <dd className="font-mono text-2xl font-semibold tabular-nums">{value}</dd>
                <dt className="eyebrow">{label}</dt>
              </div>
            ))}
          </dl>
          <section className="space-y-3">
            <p className="eyebrow">Agent personas · {world.data.agent_profiles.length}</p>
            <ul className="max-h-[488px] space-y-2 overflow-y-auto pr-1">
              {world.data.agent_profiles.map((profile) => (
                <li key={profile.agent_id} className="space-y-1.5 rounded-lg border p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-sm font-semibold">{profile.name || profile.agent_id}</span>
                    <span className="text-muted-foreground flex shrink-0 items-center gap-1.5 font-mono text-[10px] uppercase">
                      <span
                        aria-hidden
                        className="size-1.5 rounded-full"
                        style={{ background: groupColour(ARCHETYPES, profile.archetype) }}
                      />
                      {profile.archetype.replaceAll("_", " ")}
                    </span>
                  </div>
                  <p className="text-muted-foreground font-mono text-[10px]">{profile.agent_id}</p>
                  {profile.goals[0] ? (
                    <p className="text-muted-foreground line-clamp-2 text-xs">{profile.goals[0]}</p>
                  ) : null}
                </li>
              ))}
            </ul>
          </section>
        </aside>
      </div>

      <LaunchRunForm worldId={id} />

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
