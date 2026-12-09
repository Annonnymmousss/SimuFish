"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ScenarioCreate } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

export function useScenarios(limit = 20, offset = 0) {
  return useQuery({
    queryKey: queryKeys.scenarios(limit, offset),
    queryFn: () => api.listScenarios({ limit, offset }),
  });
}

export function useScenario(id: string) {
  return useQuery({ queryKey: queryKeys.scenario(id), queryFn: () => api.getScenario(id) });
}

export function useCreateScenario() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: ScenarioCreate) => api.createScenario(body),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["scenarios"] }),
  });
}

export function useDeleteScenario() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.deleteScenario(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["scenarios"] }),
  });
}
