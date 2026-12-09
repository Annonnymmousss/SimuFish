/** Centralised query keys so invalidation never relies on matching string literals. */
export const queryKeys = {
  scenarios: (limit: number, offset: number) => ["scenarios", { limit, offset }] as const,
  scenario: (id: string) => ["scenario", id] as const,
  readiness: ["readiness"] as const,
  /** `tick` is the latest round boundary seen on the stream, so status refetches per round. */
  run: (id: string, tick = 0) => ["run", id, tick] as const,
  runCost: (id: string, tick = 0) => ["run-cost", id, tick] as const,
  repeats: (groupId: string) => ["repeats", groupId] as const,
  divergence: (groupId: string, baselineGroupId: string) =>
    ["divergence", groupId, baselineGroupId] as const,
  agent: (runId: string, agent: string) => ["agent", runId, agent] as const,
  agentMemories: (
    runId: string,
    agent: string,
    page: { offset: number; limit: number; kind?: string },
  ) => ["agent-memories", runId, agent, page] as const,
  agentMemory: (runId: string, agent: string, memory: string, round: number) =>
    ["agent-memory", runId, agent, memory, round] as const,
  retrievalPreview: (runId: string, agent: string, body: unknown) =>
    ["retrieval-preview", runId, agent, body] as const,
  build: (id: string) => ["build", id] as const,
  world: (id: string) => ["world", id] as const,
  worldVersions: (scenarioId: string) => ["world-versions", scenarioId] as const,
};
