# Changelog

Entries are added as each roadmap subphase lands. Format: `phase · what landed`.

## [Unreleased]

### Phase 1 — LLM plumbing
- 1.4 Cost accounting and budget guardrails: every call writes one `token_ledger` row (run, agent,
  task, model, outcome, tokens, latency, cache hit, attempts, notional cost) — including failures
  and replays, so "where did the tokens go?" is answerable from data. A per-run token ceiling is
  checked *before* a provider is reached and raises `BudgetExhaustedError`, which never retries and
  never fails over (the budget is per run, not per provider). `GET /api/v1/runs/{id}/cost` returns
  the rollup with a by-model and by-task breakdown.
  - Attribution uses a context variable (`call_context(run_id, agent_id)`), so the Phase 10 loop
    sets it once per turn instead of threading ids through every call site; concurrent agent turns
    cannot see each other's context.
  - Replays are recorded but non-billable: they neither spend budget nor are blocked by one, so a
    run that is out of budget stays reproducible.
  - `LedgerEntry`/`CostRollup` moved to `app/domain/cost.py` — import-linter caught infrastructure
    importing the LLM layer for them, and a value object both layers need belongs in the domain.
  - An empty completion caused by output-budget starvation is now non-retryable: a reasoning model
    starved at the same ceiling fails identically, so retrying it wasted three attempts and tripped
    the circuit breaker (observed live with gpt-oss-20b at a 256-token cap).
- 1.3 Response cache and deterministic replay (`llm_cache`): key = SHA-256 of prompt, model,
  sampling and `prompt_version`, so editing a prompt invalidates its recordings and a parameter the
  model ignores does not fragment the cache. Three modes — `live` (call and record), `cache_first`
  (replay when recorded), `replay_only` (serve only recordings; a miss raises `CacheMissError`
  naming the fix). Tests and CI run in `replay_only`, so they cost zero tokens and replay identical
  bytes. `make record t=<path>` re-records intentionally.
  - The cache sits **above** admission control and breakers: a replay costs the provider nothing, so
    it must not spend a free-tier quota. Verified: 50 replays leave the daily counter untouched.
  - Checked per candidate, so a run that failed over still replays from the model that served it.
- 1.2 Rate limiting, retries, breakers and failover, behind one `ModelRouter.complete(task, request)`:
  priority admission control (RPM/TPM token buckets per model plus a **Postgres-persisted** RPD
  counter that a restart cannot reset, resetting on each model's own timezone boundary),
  full-jitter exponential backoff that honours a provider's `retry_after`, two-tier circuit breakers
  (model and provider, with half-open probes and doubling cooldowns), and provider failover. The
  route taken is recorded on every response and on `AllCandidatesFailedError`.
  - When capacity is short, waiters are served by priority, not arrival: a persona turn that blocks
    the simulation loop outranks a reflection, which outranks a report.
  - Breakers count calls, not candidates, so three failed attempts are three pieces of evidence.
  - `make llm-smoke` now also makes one routed call and prints the route.
- 1.1 Provider adapters and model registry: one `ChatProvider` contract over Gemini, Groq and
  Ollama (a single LangChain-backed adapter plus a per-provider builder, `max_retries=0` because
  the router owns retries); a registry declaring capabilities, free-tier limits and list prices;
  a task -> model policy map; and `SIMUFISH_LLM_PROVIDER_OVERRIDE` to move the whole app onto one
  provider. Every provider exception is classified once into a retry-aware error hierarchy.
  Verified against live providers with `make llm-smoke`.
  - Readiness is a deployment signal: missing provider credentials make `/readyz` 503 and name the
    unroutable tasks. The integration fixtures are hermetic (explicit settings, no ambient `.env`),
    so the suite behaves identically with and without real keys.
  - A blank env value (`SIMUFISH_LLM_PROVIDER_OVERRIDE=`) now means "unset" instead of failing
    settings validation at startup.
  - Registry corrections found by calling the real API: `gemini-2.5-flash*` is retired for new
    keys, the 3.x models are served on the **v1** path (v1beta 404s), and `gemini-3.5-flash-lite`
    uses **fixed sampling** (temperature ignored) — now declared as `supports_temperature=False`.
    Current models: `gemini-3.8-flash` (~20 RPD free) and `gemini-3.5-flash-lite` (~500 RPD).

### Phase 0 — Foundations & skeleton
- 0.1 Tooling: `uv` project (Python 3.12), ruff, mypy (strict on `app/domain` + `app/memory`),
  pytest, pre-commit, `Makefile`, documented `.env.example`, Postgres 16 + pgvector via docker compose.
- 0.2 FastAPI skeleton: layered package per PRD 12.1, app factory + lifespan (DB pool, model
  registry warm-up), typed settings, structlog JSON logging with request ids, one error envelope,
  `/healthz` + `/readyz`, layering enforced by import-linter and a unit test.
- 0.3 Persistence: async SQLAlchemy 2.0 engine, repository pattern, Alembic (pgvector extension +
  `scenarios`), Scenario CRUD as the reference vertical slice, integration tests on a throwaway DB.
- 0.4 Frontend skeleton in `platform/`: Next.js 16 App Router, Tailwind 4, shadcn/ui, TanStack Query,
  API types generated from OpenAPI (`make types`), scenario list/create screen, backend status badges.
- 0.5 CI: GitHub Actions — lint, mypy, import contracts, migration up/down/up, tests with Postgres.
  Backend only; the frontend should checked locally (`npm run typecheck && npm run build`).
