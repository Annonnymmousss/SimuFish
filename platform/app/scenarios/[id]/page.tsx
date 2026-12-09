"use client";

/**
 * One scenario and the worlds built from it: the step between "scenario" and
 * "world" on the demo path. Every listed version is approved and immutable, so
 * the newest is only a default, never a replacement for the others.
 */
import { use } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { ApiError } from "@/lib/api";
import { useScenario } from "@/features/scenarios/use-scenarios";
import { useBuildWorld, useWorldVersions } from "@/features/worlds/use-worlds";

function message(error: unknown): string {
  return error instanceof ApiError ? `${error.code}: ${error.message}` : String(error);
}

export default function ScenarioPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const router = useRouter();
  const scenario = useScenario(id);
  const versions = useWorldVersions(id);
  const build = useBuildWorld();

  if (scenario.isPending) return <Skeleton className="h-64 w-full" />;
  if (scenario.error) return <p className="text-destructive text-sm">{message(scenario.error)}</p>;

  /** Building suspends on the review interrupt, so this lands on the review page. */
  async function buildWorld() {
    const draft = await build.mutateAsync(id);
    router.push(`/builds/${draft.build_id}`);
  }

  return (
    <div className="space-y-6">
      <section className="space-y-2">
        <Link href="/" className="text-muted-foreground text-sm hover:underline">
          ← Scenarios
        </Link>
        <h1 className="text-2xl font-semibold tracking-tight">{scenario.data.title}</h1>
        <p className="text-muted-foreground max-w-3xl text-sm whitespace-pre-wrap">
          {scenario.data.prompt}
        </p>
        <p className="text-muted-foreground text-xs">
          {scenario.data.seed_docs.length} seed{" "}
          {scenario.data.seed_docs.length === 1 ? "document" : "documents"} · created{" "}
          {new Date(scenario.data.created_at).toLocaleString()}
        </p>
      </section>

      <Card>
        <CardHeader className="flex-row items-center justify-between gap-4">
          <CardTitle className="text-base">World versions</CardTitle>
          <Button size="sm" onClick={buildWorld} disabled={build.isPending}>
            {build.isPending ? "Building…" : "Build a new world"}
          </Button>
        </CardHeader>
        <CardContent className="space-y-2">
          {build.error ? <p className="text-destructive text-sm">{message(build.error)}</p> : null}
          {versions.isPending ? <Skeleton className="h-16 w-full" /> : null}
          {versions.error ? (
            <p className="text-destructive text-sm">{message(versions.error)}</p>
          ) : null}
          {versions.data && versions.data.items.length === 0 ? (
            <p className="text-muted-foreground text-sm">
              No approved world yet. Building one extracts a draft and waits for your review.
            </p>
          ) : null}
          {versions.data && versions.data.items.length > 0 ? (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-24">Version</TableHead>
                  <TableHead>Entities</TableHead>
                  <TableHead>Relationships</TableHead>
                  <TableHead>Rules</TableHead>
                  <TableHead className="w-24" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {versions.data.items.map((world, index) => (
                  <TableRow key={world.id}>
                    <TableCell>
                      <Badge variant={index === 0 ? "default" : "secondary"}>v{world.version}</Badge>
                    </TableCell>
                    <TableCell>{world.entities}</TableCell>
                    <TableCell>{world.relationships}</TableCell>
                    <TableCell>{world.rules}</TableCell>
                    <TableCell>
                      <Link href={`/worlds/${world.id}`} className="text-sm underline">
                        Open
                      </Link>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
