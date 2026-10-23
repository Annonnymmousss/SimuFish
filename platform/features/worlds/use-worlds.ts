"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ReviewBody, type ReviseBody } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

export function useBuild(buildId: string) {
  return useQuery({
    queryKey: queryKeys.build(buildId),
    queryFn: () => api.getBuild(buildId),
  });
}

export function useBuildWorld() {
  return useMutation({ mutationFn: (scenarioId: string) => api.buildWorld(scenarioId) });
}

export function useReviewBuild(buildId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: ReviewBody) => api.reviewBuild(buildId, body),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: queryKeys.build(buildId) }),
  });
}

export function useWorld(worldId: string) {
  return useQuery({
    queryKey: queryKeys.world(worldId),
    queryFn: () => api.getWorld(worldId),
  });
}

export function useWorldVersions(scenarioId: string | undefined) {
  return useQuery({
    queryKey: queryKeys.worldVersions(scenarioId ?? ""),
    queryFn: () => api.listWorldVersions(scenarioId as string),
    enabled: Boolean(scenarioId),
  });
}

/**
 * Revising returns the *next* version, so there is nothing to invalidate on the
 * one that was edited — it has not changed. The version list has.
 */
export function useReviseWorld(worldId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: ReviseBody) => api.reviseWorld(worldId, body),
    onSuccess: (world) =>
      queryClient.invalidateQueries({ queryKey: queryKeys.worldVersions(world.scenario_id) }),
  });
}
