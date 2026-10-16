/** Centralised query keys so invalidation never relies on matching string literals. */
export const queryKeys = {
  scenarios: (limit: number, offset: number) => ["scenarios", { limit, offset }] as const,
  readiness: ["readiness"] as const,
};
