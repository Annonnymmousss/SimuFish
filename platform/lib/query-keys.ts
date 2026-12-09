/** Centralised query keys so invalidation never relies on matching string literals. */
export const queryKeys = {
  scenarios: (limit: number, offset: number) => ["scenarios", { limit, offset }] as const,
  scenario: (id: string) => ["scenario", id] as const,
  readiness: ["readiness"] as const,
  build: (id: string) => ["build", id] as const,
  world: (id: string) => ["world", id] as const,
  worldVersions: (scenarioId: string) => ["world-versions", scenarioId] as const,
};
