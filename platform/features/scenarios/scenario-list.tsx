"use client";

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
import { useBuildWorld } from "@/features/worlds/use-worlds";
import { useDeleteScenario, useScenarios } from "./use-scenarios";

export function ScenarioList() {
  const router = useRouter();
  const { data, isPending, error } = useScenarios();
  const remove = useDeleteScenario();
  const build = useBuildWorld();

  /** Building suspends on the review interrupt, so this lands on the review page. */
  async function buildWorld(scenarioId: string) {
    const draft = await build.mutateAsync(scenarioId);
    router.push(`/builds/${draft.build_id}`);
  }

  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between">
        <CardTitle className="flex items-baseline gap-3 text-base">
          <span className="text-muted-foreground font-mono text-xs">02</span>Saved scenarios{data ? ` (${data.total})` : ""}
        </CardTitle>
      </CardHeader>
      <CardContent>
        {isPending && (
          <div className="space-y-2">
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-full" />
          </div>
        )}

        {error && (
          <p className="text-destructive text-sm">
            {error instanceof ApiError
              ? `${error.code}: ${error.message}`
              : "Could not reach the API. Is it running on port 8000?"}
          </p>
        )}

        {data && data.items.length === 0 && (
          <p className="text-muted-foreground text-sm">
            Nothing yet. Create one above, or run <code>make seed</code>.
          </p>
        )}

        {build.error ? (
          <p className="text-destructive pb-2 text-sm">
            {build.error instanceof ApiError
              ? `${build.error.code}: ${build.error.message}`
              : String(build.error)}
          </p>
        ) : null}

        {data && data.items.length > 0 && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Title</TableHead>
                <TableHead>Prompt</TableHead>
                <TableHead className="w-24">Seed docs</TableHead>
                <TableHead className="w-40">Created</TableHead>
                <TableHead className="w-44" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.items.map((scenario) => (
                <TableRow key={scenario.id}>
                  <TableCell className="font-medium">
                    <Link href={`/scenarios/${scenario.id}`} className="hover:underline">
                      {scenario.title}
                    </Link>
                  </TableCell>
                  <TableCell className="text-muted-foreground max-w-sm truncate">
                    {scenario.prompt}
                  </TableCell>
                  <TableCell>
                    <Badge variant="secondary">{scenario.seed_docs.length}</Badge>
                  </TableCell>
                  <TableCell className="text-muted-foreground text-xs">
                    {new Date(scenario.created_at).toLocaleString()}
                  </TableCell>
                  <TableCell className="space-x-1 whitespace-nowrap">
                    <Button
                      size="sm"
                      onClick={() => buildWorld(scenario.id)}
                      disabled={build.isPending}
                    >
                      {build.isPending ? "Building…" : "Build world"}
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => remove.mutate(scenario.id)}
                      disabled={remove.isPending}
                    >
                      Delete
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
