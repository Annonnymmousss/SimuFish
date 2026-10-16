"use client";

import { useQuery } from "@tanstack/react-query";
import { Badge } from "@/components/ui/badge";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

const TONE = {
  ok: "default",
  disabled: "secondary",
  error: "destructive",
} as const;

/** Renders /readyz so the dev stack's state is visible without reading logs. */
export function SystemStatus() {
  const { data, error } = useQuery({
    queryKey: queryKeys.readiness,
    queryFn: api.readiness,
    refetchInterval: 30_000,
  });

  if (error) {
    return (
      <div className="text-destructive text-xs">
        API unreachable — start it with <code>make api</code>.
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <span className="text-muted-foreground">backend</span>
      {data
        ? Object.entries(data.components).map(([name, component]) => (
            <Badge key={name} variant={TONE[component.status]}>
              {name}: {component.status}
            </Badge>
          ))
        : <Badge variant="secondary">checking…</Badge>}
    </div>
  );
}
