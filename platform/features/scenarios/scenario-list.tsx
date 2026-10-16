"use client";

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
import { useDeleteScenario, useScenarios } from "./use-scenarios";

export function ScenarioList() {
  const { data, isPending, error } = useScenarios();
  const remove = useDeleteScenario();

  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between">
        <CardTitle className="text-base">
          Saved scenarios{data ? ` (${data.total})` : ""}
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

        {data && data.items.length > 0 && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Title</TableHead>
                <TableHead>Prompt</TableHead>
                <TableHead className="w-24">Seed docs</TableHead>
                <TableHead className="w-40">Created</TableHead>
                <TableHead className="w-20" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.items.map((scenario) => (
                <TableRow key={scenario.id}>
                  <TableCell className="font-medium">{scenario.title}</TableCell>
                  <TableCell className="text-muted-foreground max-w-sm truncate">
                    {scenario.prompt}
                  </TableCell>
                  <TableCell>
                    <Badge variant="secondary">{scenario.seed_docs.length}</Badge>
                  </TableCell>
                  <TableCell className="text-muted-foreground text-xs">
                    {new Date(scenario.created_at).toLocaleString()}
                  </TableCell>
                  <TableCell>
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
