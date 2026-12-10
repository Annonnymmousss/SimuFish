/**
 * Typed API client.
 *
 * Every type here is derived from `types/api.d.ts`, which is generated from the
 * backend's OpenAPI schema (`npm run gen:types`). Nothing about the API shape is
 * hand-written on the frontend — the backend contract is the single source of truth.
 */
import type { components, paths } from "@/types/api";
import { readApiKey } from "@/lib/api-key";

export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

type Json = Record<string, unknown>;

export type RunEvent =
  paths["/api/v1/runs/{run_id}/event"]["get"]["responses"]["200"]["content"]["application/json"];
export type StoredReport =
  paths["/api/v1/runs/{run_id}/reports/{report_id}"]["get"]["responses"]["200"]["content"]["application/json"];

export type Scenario =
  paths["/api/v1/scenarios/{scenario_id}"]["get"]["responses"]["200"]["content"]["application/json"];
export type ScenarioPage =
  paths["/api/v1/scenarios"]["get"]["responses"]["200"]["content"]["application/json"];
export type ScenarioCreate =
  paths["/api/v1/scenarios"]["post"]["requestBody"]["content"]["application/json"];
export type Readiness =
  paths["/readyz"]["get"]["responses"]["200"]["content"]["application/json"];
export type Build =
  paths["/api/v1/builds/{build_id}"]["get"]["responses"]["200"]["content"]["application/json"];
export type ReviewBody =
  paths["/api/v1/builds/{build_id}/review"]["post"]["requestBody"]["content"]["application/json"];
export type World =
  paths["/api/v1/worlds/{world_id}"]["get"]["responses"]["200"]["content"]["application/json"];
export type WorldVersions =
  paths["/api/v1/worlds"]["get"]["responses"]["200"]["content"]["application/json"];
export type ReviseBody =
  paths["/api/v1/worlds/{world_id}"]["patch"]["requestBody"]["content"]["application/json"];
/** The field edits a review round or a revision carries. */
export type Edits = ReviseBody["edits"];

export type RunProvenance =
  paths["/api/v1/runs/{run_id}/config"]["get"]["responses"]["200"]["content"]["application/json"];
export type ConfigComparison =
  paths["/api/v1/runs/{run_id}/config/diff/{other_id}"]["get"]["responses"]["200"]["content"]["application/json"];

type Schemas = components["schemas"];

export type CreateRun =
  paths["/api/v1/runs"]["post"]["requestBody"]["content"]["application/json"];
export type RunLaunch =
  paths["/api/v1/runs"]["post"]["responses"]["201"]["content"]["application/json"];
export type RunReport =
  paths["/api/v1/runs/{run_id}"]["get"]["responses"]["200"]["content"]["application/json"];
export type RunCost =
  paths["/api/v1/runs/{run_id}/cost"]["get"]["responses"]["200"]["content"]["application/json"];
export type RepeatResults =
  paths["/api/v1/runs/repeats/{group_id}"]["get"]["responses"]["200"]["content"]["application/json"];
export type PairedLaunch =
  paths["/api/v1/runs/repeats/{group_id}/pair"]["post"]["responses"]["201"]["content"]["application/json"];
export type DivergenceReport =
  paths["/api/v1/runs/repeats/{group_id}/divergence"]["get"]["responses"]["200"]["content"]["application/json"];
export type GenerateReport =
  paths["/api/v1/runs/{run_id}/report"]["post"]["requestBody"]["content"]["application/json"];
/** One SSE frame's `data`; the stream endpoint publishes this schema. */
export type StreamRecord =
  paths["/api/v1/runs/{run_id}/stream"]["get"]["responses"]["200"]["content"]["text/event-stream"];
export type StreamKind = StreamRecord["kind"];
/** What `data` holds for each kind (see app/services/{execution,broadcast}.py). */
export type StreamPayloads = {
  round_started: Schemas["Schedule"];
  action: Schemas["AgentDeliberation"];
  event: Schemas["Event"];
  belief_changed: Schemas["Event"];
  metrics: Schemas["RoundMetrics"];
  round_done: { usage_total: Schemas["TokenUsage"]; usage_round: Schemas["TokenUsage"] };
  run_done: Schemas["ExecutionRecord"];
  error: { reason: string; status: string; code?: string | null };
};

type AgentPath = "/api/v1/runs/{run_id}/agents/{agent_id}";
export type AgentInspection =
  paths[AgentPath]["get"]["responses"]["200"]["content"]["application/json"];
export type MemoryPage =
  paths[`${AgentPath}/memories`]["get"]["responses"]["200"]["content"]["application/json"];
export type MemoryKind = NonNullable<
  NonNullable<paths[`${AgentPath}/memories`]["get"]["parameters"]["query"]>["kind"]
>;
export type PreviewRequest =
  paths[`${AgentPath}/retrieval-preview`]["post"]["requestBody"]["content"]["application/json"];
export type RetrievalPreview =
  paths[`${AgentPath}/retrieval-preview`]["post"]["responses"]["200"]["content"]["application/json"];
export type RetrievalWeights = Schemas["RetrievalWeights"];
export type Deliberation = Schemas["AgentDeliberation"];

export type AgentReply = paths["/api/v1/runs/{run_id}/agents/{agent_id}/chat"]["post"]["responses"]["200"]["content"]["application/json"];
export type AgentMemory = paths["/api/v1/runs/{run_id}/agents/{agent_id}/memories/{memory_id}"]["get"]["responses"]["200"]["content"]["application/json"];

/** Mirrors the backend's single error envelope: {error:{code,message,details,request_id}}. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details: Json = {},
    readonly requestId: string | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase();
  const key = method === "GET" || method === "HEAD" ? null : readApiKey();
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(key ? { "X-API-Key": key } : {}),
      ...init?.headers,
    },
    cache: "no-store",
  });

  if (!response.ok) {
    let code = "http_error";
    let message = response.statusText;
    let details: Json = {};
    let requestId: string | null = response.headers.get("X-Request-ID");
    try {
      const body = (await response.json()) as {
        error?: { code?: string; message?: string; details?: Json; request_id?: string | null };
      };
      code = body.error?.code ?? code;
      message = body.error?.message ?? message;
      details = body.error?.details ?? {};
      requestId = body.error?.request_id ?? requestId;
      if (code === "unauthorized") {
        // Not only writes: a few reads that spend model or embedding work are POSTs.
        message = readApiKey()
          ? "The write key you set was refused. Check it under the key icon in the top bar."
          : "This action needs the deployment's write key. Set it under the key icon in the top bar.";
      }
    } catch {
      /* non-JSON error body: keep the status text */
    }
    throw new ApiError(response.status, code, message, details, requestId);
  }

  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

const runPath = (id: string) => `/api/v1/runs/${encodeURIComponent(id)}`;

export const api = {
  createRun: (body: CreateRun) =>
    request<RunLaunch>("/api/v1/runs", { method: "POST", body: JSON.stringify(body) }),
  getRun: (id: string) => request<RunReport>(runPath(id)),
  getRunCost: (id: string) => request<RunCost>(`${runPath(id)}/cost`),
  getRepeats: (groupId: string) =>
    request<RepeatResults>(`/api/v1/runs/repeats/${encodeURIComponent(groupId)}`),
  pairCondition: (groupId: string, questions: Record<string, string>) =>
    request<PairedLaunch>(`/api/v1/runs/repeats/${encodeURIComponent(groupId)}/pair`, {
      method: "POST",
      body: JSON.stringify({ questions }),
    }),
  getDivergence: (groupId: string, baselineGroupId: string) =>
    request<DivergenceReport>(
      `/api/v1/runs/repeats/${encodeURIComponent(groupId)}/divergence?baseline_group_id=${encodeURIComponent(baselineGroupId)}`,
    ),
  generateReport: (runId: string, body: GenerateReport) =>
    request<StoredReport>(`${runPath(runId)}/report`, { method: "POST", body: JSON.stringify(body) }),
  controlRun: (id: string, action: "pause" | "resume" | "cancel") =>
    request<RunReport>(`${runPath(id)}/${action}`, { method: "POST" }),
  /** For `EventSource`, which reconnects with `Last-Event-ID` on its own. */
  runStreamUrl: (id: string) => `${API_BASE_URL}${runPath(id)}/stream`,

  inspectAgent: (id: string, agent: string) =>
    request<AgentInspection>(`${runPath(id)}/agents/${encodeURIComponent(agent)}`),
  listAgentMemories: (
    id: string,
    agent: string,
    params: { offset: number; limit: number; kind?: MemoryKind },
  ) => {
    const query = new URLSearchParams({ offset: String(params.offset), limit: String(params.limit) });
    if (params.kind) query.set("kind", params.kind);
    return request<MemoryPage>(`${runPath(id)}/agents/${encodeURIComponent(agent)}/memories?${query}`);
  },
  previewRetrieval: (id: string, agent: string, body: PreviewRequest, signal?: AbortSignal) =>
    request<RetrievalPreview>(`${runPath(id)}/agents/${encodeURIComponent(agent)}/retrieval-preview`, {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    }),
  askAgent: (id: string, agent: string, body: { question: string; as_of_round: number }, signal?: AbortSignal) =>
    request<AgentReply>(`/api/v1/runs/${encodeURIComponent(id)}/agents/${encodeURIComponent(agent)}/chat`, { method: "POST", body: JSON.stringify(body), signal }),
  getAgentMemory: (id: string, agent: string, memory: string, round: number) =>
    request<AgentMemory>(`/api/v1/runs/${encodeURIComponent(id)}/agents/${encodeURIComponent(agent)}/memories/${encodeURIComponent(memory)}?as_of_round=${round}`),
  getReport: (runId: string, reportId: string) =>
    request<StoredReport>(`/api/v1/runs/${encodeURIComponent(runId)}/reports/${encodeURIComponent(reportId)}`),
  getRunEvent: (id: string, eventId: string) =>
    request<RunEvent>(`/api/v1/runs/${encodeURIComponent(id)}/event?event_id=${encodeURIComponent(eventId)}`),
  getRunConfig: (id: string) => request<RunProvenance>(`/api/v1/runs/${encodeURIComponent(id)}/config`),
  diffRunConfig: (id: string, other: string) =>
    request<ConfigComparison>(`/api/v1/runs/${encodeURIComponent(id)}/config/diff/${encodeURIComponent(other)}`),
  compareRunConfig: (id: string, other: string, declared_paths: string[]) =>
    request<ConfigComparison>(`/api/v1/runs/${encodeURIComponent(id)}/compare/${encodeURIComponent(other)}`, {
      method: "POST", body: JSON.stringify({ declared_paths }),
    }),
  listScenarios: (params: { limit?: number; offset?: number } = {}) => {
    const query = new URLSearchParams({
      limit: String(params.limit ?? 20),
      offset: String(params.offset ?? 0),
    });
    return request<ScenarioPage>(`/api/v1/scenarios?${query}`);
  },
  getScenario: (id: string) => request<Scenario>(`/api/v1/scenarios/${encodeURIComponent(id)}`),
  createScenario: (body: ScenarioCreate) =>
    request<Scenario>("/api/v1/scenarios", { method: "POST", body: JSON.stringify(body) }),
  deleteScenario: (id: string) =>
    request<void>(`/api/v1/scenarios/${id}`, { method: "DELETE" }),
  readiness: () => request<Readiness>("/readyz"),

  buildWorld: (scenarioId: string) =>
    request<Build>(`/api/v1/scenarios/${scenarioId}/build`, { method: "POST" }),
  getBuild: (buildId: string) => request<Build>(`/api/v1/builds/${buildId}`),
  reviewBuild: (buildId: string, body: ReviewBody) =>
    request<Build>(`/api/v1/builds/${buildId}/review`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getWorld: (worldId: string) => request<World>(`/api/v1/worlds/${worldId}`),
  listWorldVersions: (scenarioId: string) =>
    request<WorldVersions>(`/api/v1/worlds?scenario_id=${scenarioId}`),
  /** Returns the *next* version: a world is never edited in place. */
  reviseWorld: (worldId: string, body: ReviseBody) =>
    request<World>(`/api/v1/worlds/${worldId}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
};
