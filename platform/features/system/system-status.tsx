"use client";

import { useQuery } from "@tanstack/react-query";
import { cn } from "cn";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

/**
 * /readyz as one dot and a word, with each component in the tooltip: enough to
 * see at a glance whether the stack is up without reading logs.
 */
export function SystemStatus() {
  const { data, error } = useQuery({
    queryKey: queryKeys.readiness,
    queryFn: api.readiness,
    refetchInterval: 30_000,
  });

  const components = data ? Object.entries(data.components) : [];
  const failing = components.filter(([, c]) => c.status === "error");
  const state = error ? "offline" : !data ? "checking" : failing.length ? "degraded" : "ready";
  const detail = error
    ? "API unreachable: start it with make api"
    : components.map(([name, c]) => `${name}: ${c.status}`).join(" · ") || "checking…";

  return (
    <span
      className="text-muted-foreground mr-2 hidden items-center gap-2 font-mono text-[11px] tracking-[0.12em] uppercase sm:flex"
      title={detail}
      aria-label={`Backend ${state}. ${detail}`}
    >
      <span
        aria-hidden
        className={cn(
          "size-1.5 rounded-full",
          state === "ready" && "bg-[var(--graph-3)]",
          state === "degraded" && "bg-[var(--graph-4)]",
          state === "offline" && "bg-destructive",
          state === "checking" && "bg-muted-foreground",
        )}
      />
      {state}
    </span>
  );
}
