# SimuFish — Learning & Implementation Roadmap

**Version:** 1.0 · **Date:** 2026-10-16 · Companion to [PRD.md](./PRD.md)

Sixteen phases. Each phase is a **learning corner**: you study the concept, build it properly,
prove it with a check, and write a note explaining it in your own words. Nothing is "basic" —
the memory layer and the agent layer are built to production standards (hybrid retrieval,
reranking, bi-temporal invalidation, durable execution, circuit breakers, benchmarked evals).
The frontend is deliberately *not* a learning corner and is assembled from off-the-shelf parts
(PRD §11.1).

---

## How to work this roadmap

**Every phase has the same five-part shape:**

| Part | Meaning |
|---|---|
| `N.0 Learn` | Read/watch first, then answer the questions in your note. **No code until the questions are answerable.** |
| `N.1 … N.x` | Build subphases, in order. Each is a few hours. |
| `Exit criteria` | Objectively checkable. If you can't tick them, the phase isn't done. |
| `Note` | `docs/notes/NN-slug.md` — explain the mechanism in your own words, in ≤1 page, with one code snippet and one "what I got wrong". |
| `Pitfalls` | Known traps, so you lose hours instead of days. |

**Global definition of done for every subphase**
- [ ] Code has type hints and passes `ruff` + `mypy --strict` on changed files
- [ ] At least one test (unit, or integration with cached LLM responses)
- [ ] Visible in a trace (Langfuse/LangSmith) if it touches an LLM
- [ ] No secrets, no hardcoded model names outside the model registry
- [ ] A one-line entry in `docs/CHANGELOG.md`

**Rules that keep this from becoming a 6-month project**
1. **Vertical slices.** Every phase from 4 onward ends with something you can run end-to-end.
2. **Timebox research.** Max 1 session of reading per phase; anything deeper goes in a `questions.md` backlog.
3. **Replay mode first.** Build the LLM response cache in Phase 1 so later phases iterate with zero API calls and zero quota burn.
4. **One library at a time.** Don't add a dependency until the hand-rolled version hurts; then add it and write down why.
5. **Phase 15 is optional** and only after v1 ships.

**Effort unit:** 1 session ≈ 2–3 focused hours. Totals are estimates, not deadlines.

---

## Phase index

| # | Phase | Learning corner | Sessions | Done |
|---|---|---|---|---|
| 0 | Foundations & skeleton | Layered architecture, config, migrations | 4–5 | [x] |
| 1 | LLM plumbing: ModelRouter & observability | Rate-limit engineering, reliability, tracing | 5–6 | [x] |
| 2 | One agent, done properly | Agent anatomy, structured-output reliability | 4–5 | [x] |
| 3 | LangGraph core: durable orchestration | Durable execution, interrupts, time travel, fan-out | 5–6 | [x] |
| 4 | World Builder & knowledge graph | Structured extraction, entity resolution, graph context | 4–5 | [x] |
| 5 | **Memory I** — schema, write path, storage | Vector DB engineering, reconciliation | 5–6 | [x] |
| 6 | **Memory II** — retrieval | Hybrid search, RRF, reranking, ablation | 6–7 | [~] |
| 7 | **Memory III** — lifecycle | Reflection, bi-temporal invalidation, self-editing memory | 6–7 | [x] |
| 8 | **Memory evaluation & benchmarks** | Evaluating non-deterministic systems | 4–5 | [~] |
| 9 | Persona agents & action system | Personas as mechanisms, rule engines | 4–5 | [~] |
| 10 | Simulation loop | Orchestration under hard rate limits, streaming | 5–6 | [~] |
| 11 | Robustness, determinism & comparison | Defensible claims, sensitivity analysis | 4–5 | [~] |
| 12 | Analyst, Critic & interrogation | Grounding and anti-hallucination contracts | 4–5 | [~] |
| 13 | Frontend assembly (time-boxed) | — (assembly only) | 5–6 | [~] |
| 14 | Hardening, deploy & showcase | Ops, docs, demo | 4–5 | [~] |
| 15 | *Optional:* rent vs build comparison | Build-vs-buy judgment | 3–4 | [ ] |

**Total:** ~65–80 sessions for Phases 0–14. First end-to-end demo lands at Phase 10.

`[~]` means every subphase is done but an exit criterion is not met. Phase 9.4
closed Phase 4's deferred roster criterion: new builds generate 16 editable
personas and persist them only after the existing human approval interrupt.

---

# Phase 0 — Foundations & skeleton

**Learning corner:** how a production Python service is actually laid out — strict layering,
typed config, migrations, and a repo that a stranger can boot in one command.
**Depends on:** nothing. **Sessions:** 4–5.

### 0.0 Learn
- [x] Read: FastAPI *Bigger Applications*; `pydantic-settings` docs; SQLAlchemy 2.0 async ORM quickstart; Alembic autogenerate tutorial
- [x] Read: `uv` project workflow (`uv init`, `uv add`, `uv run`, lockfiles)
- [x] Answer in note: Why does `domain/` import nothing? What breaks the day a router imports a SQLAlchemy model directly? What does a repository buy you over calling the session everywhere?

### 0.1 Repo & tooling
- [x] Python 3.12 + `uv`; `pyproject.toml` with dependency groups (`dev`, `evals`)
- [x] `ruff` (lint+format), `mypy --strict` on `app/domain` and `app/memory`, `pytest` + `pytest-asyncio`
- [x] `pre-commit` hooks; `Makefile` targets: `dev up down test lint migrate seed eval`
- [x] `.env.example` with every key documented; secrets never committed
- [x] `docker-compose.yml`: Postgres 16 + `pgvector` (`pgvector/pgvector:pg16`), volume, healthcheck

### 0.2 FastAPI skeleton with real layering
- [x] Directory tree exactly as PRD §12.1, with `__init__.py` docstrings stating each layer's rule
- [x] App factory + `lifespan` (DB pool open/close, model registry warm-up)
- [x] `core/config.py` typed settings; `core/logging.py` structlog JSON logs with request-id middleware
- [x] Error envelope: one exception hierarchy → one JSON shape `{error:{code,message,details,request_id}}`
- [x] `/healthz` (liveness) and `/readyz` (DB + embedding model loaded)
- [x] Import-linter (or a test) that **fails the build** if `domain/` imports FastAPI/SQLAlchemy/LangChain

### 0.3 Persistence foundation
- [x] Async engine + session dependency; `infra/repositories/base.py`
- [x] Alembic wired to the async engine; first migration: `scenarios`
- [x] Repository + service + router for `Scenario` CRUD (the reference vertical slice)
- [x] Integration test with a throwaway test database (`pytest` fixture creating/dropping a schema)

### 0.4 Frontend skeleton (`platform/`)
- [x] `create-next-app` (App Router, TS) + Tailwind + `shadcn init` inside `platform/`
- [x] `openapi-typescript` script: `make types` regenerates `platform/types/api.d.ts` from `/openapi.json`
- [x] One page listing scenarios via TanStack Query (proves the contract works end-to-end)

### 0.5 CI
- [x] GitHub Actions: lint → mypy → import contracts → migrations up/down/up → tests (with Postgres service). Backend only — the frontend is not a learning goal (PRD 11.1) and is verified locally
- [x] `docs/CHANGELOG.md` created; badge in README

**Exit criteria**
- [x] `make up && make dev` boots API + DB + web; `/healthz` green
- [ ] Create a scenario in the UI, see it persisted after a restart *(API round-trip + restart persistence verified; the browser click is pending)*
- [ ] CI green on a pull request *(workflow written; needs a push to verify)*
- [x] Layering test fails when you deliberately add a bad import — verified: pytest failed with `[('scenario.py', 'sqlalchemy')]` and import-linter reported 1 broken contract, then reverted

**Note:** `docs/notes/00-architecture-and-layering.md`
**Pitfalls:** mixing sync/async SQLAlchemy sessions · Alembic not seeing async metadata · letting Pydantic API schemas double as domain objects (they must stay separate) · skipping `.env.example` and forgetting a key three weeks later.

---

# Phase 1 — LLM plumbing: ModelRouter & observability

**Learning corner:** the layer everybody skips and everybody later needs — provider abstraction,
rate-limit engineering, failure handling, deterministic replay, and tracing. On free tiers this is
not optional: ~10 RPM will otherwise be the thing that kills every run.
**Depends on:** 0. **Sessions:** 5–6.

### 1.0 Learn
- [x] Read: Gemini API rate limits (RPM/TPM/RPD) and Groq limits; LangChain chat-model + structured-output docs; LangChain agent **middleware** concept
- [x] Read: retries with exponential backoff **and jitter**; the circuit-breaker pattern (closed/open/half-open); token-bucket rate limiting
- [x] Read: OpenTelemetry GenAI semantic conventions; Langfuse self-host (docker) quickstart
- [x] Answer in note: Why is a token bucket per *dimension* (RPM, TPM, RPD) needed instead of one global semaphore? What exactly does jitter prevent? Why cache on `(prompt_hash, model, params, seed)` and not on the prompt alone?

### 1.1 Provider adapters & model registry
- [x] Gemini / Groq / Ollama behind one `ChatProvider` interface — one adapter + a per-provider builder in `app/llm/providers.py` (a package was unnecessary), plus a shared error classifier
- [x] `llm/registry.py`: capabilities (context, max output, tools, structured output, seed, **temperature**), free-tier RPM/TPM/RPD and list prices per 1k — corrected against the live API
- [x] Task→model policy map: `world_build → gemini-flash`, `persona_turn → groq-oss-20b`, `judge → different family`, `dev → ollama`
- [x] Config-driven: switching the whole app to Ollama is one env var

### 1.2 Rate limiting, retries, breakers
- [x] Token buckets for RPM/TPM per model + an RPD counter persisted in Postgres (`llm_daily_usage`), resetting on the model's own timezone boundary (Gemini rolls over at midnight US Pacific)
- [x] Priority queue: `persona_turn` > `importance_scoring` > `reflection` > `report`
- [x] Retry policy: 429/5xx → exponential backoff + full jitter, max 4 attempts; never retry a validation error
- [x] Two-tier circuit breaker: per-model (open on consecutive failures) and per-provider; half-open probe
- [x] Failover chain: Gemini → Groq → Ollama, skipping unconfigured providers, open circuits and exhausted daily quotas; the path is recorded on every response and on the terminal error

### 1.3 Cache & deterministic replay
- [x] `llm_cache` table: key = SHA256 of `(prompt, model, params, seed, prompt_version)`; stores response + usage
- [x] Three modes: `live`, `cache-first`, **`replay-only`** (cache miss = test failure)
- [x] Tests and evals run in `replay-only` → CI costs zero tokens and is reproducible
- [x] `make record t=<path>` re-records intentionally (runs the target in `live` mode)

### 1.4 Cost & budget guardrails
- [x] `token_ledger` rows per call: run_id, agent_id, task, model, outcome, in/out tokens, latency, cache_hit, attempts, failed_over, notional cost — written for failures and replays too
- [x] Per-run hard ceiling + per-phase soft warnings; exceeding the ceiling raises `BudgetExhausted`, which callers handle as **graceful degradation**, never a crash
- [x] `GET /api/v1/runs/{id}/cost` returns the ledger rollup (by model, by task, plus budget status)

### 1.5 Observability
- [x] OTel tracing in the app; Langfuse self-hosted via docker-compose as the OTLP backend
- [x] LangSmith enabled by env flag (sampled, to stay under 5k traces/mo)
- [x] Trace naming: `simufish.llm.<task>` with a child `simufish.llm.attempt`; attributes cover run_id, agent_id, prompt_version, cache_hit, attempts, failed_over, route, cost — plus the OTel GenAI conventions (`round` arrives with the simulation loop in Phase 10)
- [x] Prompt registry: prompts are files; a `prompt_version` hash is attached to every call and stored on outputs

**Exit criteria**
- [x] Fire 100 concurrent requests → no 429s escape to the caller; buckets visibly throttle (asserted on paced elapsed time)
- [~] Unplug the network → breaker opens, failover reaches Ollama, API still responds *(breaker + failover verified live, Groq → Gemini; the Ollama leg is covered by tests only, since Ollama is not installed locally)*
- [x] `replay-only` test suite runs with **0** provider calls and identical outputs twice in a row
- [x] One trace shows a full nested call with tokens and cache status — verified in a real self-hosted Langfuse: `simufish.llm.persona_turn` (root) with `simufish.llm.attempt` nested under it, Langfuse parsing our GenAI attributes into native `usage_details {input, output, total}`, plus every `simufish.*` attribute (task, run_id, agent_id, prompt_version, cache_hit, attempts, failed_over, route, cost_usd)

**Note:** `docs/notes/01-model-router-and-reliability.md`
**Pitfalls:** counting tokens only after the call (estimate before, reconcile after) · retrying non-idempotent writes · caching on prompt text while silently changing temperature · forgetting RPD resets at a provider-specific timezone.

---

# Phase 2 — One agent, done properly

**Learning corner:** everything that makes an agent reliable, learned on **one** agent before there are sixteen.
**Depends on:** 1. **Sessions:** 4–5.

### 2.0 Learn
- [x] Read: LangChain `create_agent` + middleware; structured output (`with_structured_output`, tool-calling vs JSON mode)
- [x] Read: validation-gate / repair-loop pattern; typed tool-error envelopes; idempotency keys
- [x] Read: LLM-as-judge best practices (explicit rubric, chain-of-thought, position rotation, different model family, Cohen's κ ≥ 0.6)
- [x] Answer in note: What are the three failure classes of structured output and the right response to each? Why must the judge be a different model family than the generator?

### 2.1 Prompt discipline
- [x] Prompts as files with a renderer and required-variable checks — versioned by **content hash** rather than a `v1` in the filename, so there is no version to remember to bump (landed with 1.5)
- [x] Prompt contract: Role, Task, Inputs, Output, Constraints, *When you do not know* — each with a body, with `Inputs` explaining every declared variable; enforced by `validate_all()` and a CI test; `smoke.*` utility prompts are exempt
- [x] `prompt_version` recorded on every output row: ledger rows for live calls, replays and failures, plus a `tokens_by_prompt_version` breakdown on the cost endpoint

### 2.2 Structured output + validation gates
- [x] Pydantic output models with field constraints and enums (never free-text where an enum fits)
- [x] Gate 1 schema parse → on failure, **repair prompt** with the validation error, max 2 attempts
- [x] Gate 2 semantic checks: `ids_exist` (referenced ids exist) and `in_choices` (action is in this turn's legal set). Numeric ranges stay in the schema as `Field(ge=, le=)` — gate 1 already states them precisely to the repair loop
- [x] Gate 3 degraded fallback (rule-based default) so the pipeline never halts on one bad generation
- [x] Metrics: `structured_first_pass_rate` derivable from the ledger (attempt index per row) and reported on the cost endpoint

### 2.3 Tools, done properly
- [x] Two real tools over real rows — `get_scenario` and `search_scenarios` (events and entities do not exist until Phase 4; these are what Phase 4's world builder will read)
- [x] Typed error envelope `{ok, error_code, retryable, message}` — tools never raise; `ToolFailure` names expected failures so `not_found` is distinguishable from an outage
- [x] Idempotency key `(run_id, round, agent_id, tool, args_hash)` so a checkpoint replay can't double-write — the write and its record commit in one transaction, so neither a crash between them nor a concurrent duplicate can leave a second side effect
- [x] Tool-call budget per turn; exceeding it returns `budget_exhausted` and `ToolBelt.exhausted` tells the loop to answer with what it has (the loop itself lands in Phase 3)

### 2.4 Middleware
- [x] Middleware for secret scrubbing, context trimming, a request-size guard and shaping reports, wired as the app's **default** LLM path (`app.state.llm`; no bare router is published). Retry, tracing and the token budget already live in the router (1.2/1.4/1.5) and were not duplicated. Loop-level LangChain `create_agent` middleware is Phase 3, and separate from this
- [x] Order proved by test: `trim` then `guard` succeeds where `guard` then `trim` raises. `record_shaping` is position-independent (it works on the way out) and a test documents that too

### 2.5 Eval harness v0
- [x] Golden dataset: 15 cases as YAML, scored in bands with abstention cases included
- [x] `pytest` runner in `replay-only` mode; assertions mix exact checks and judge scores
- [x] Judge with explicit rubric + CoT + rotated option order; **κ = 0.67** against 20 hand labels (85% agreement), and judged scores are ignored unless κ ≥ 0.6
- [x] `make eval-agent` prints a scorecard; CI replays committed fixtures (`FileCacheStore`), so evals gate the build without spending a token

**Exit criteria**
- [x] Feed deliberately broken model output (malformed JSON, invalid enum, unknown ID) → handled at the right gate, no 500s. A live run added a case I had not imagined: the model answering with the JSON *schema*
- [x] `structured_output_first_pass_rate` ≥ 0.9 on the golden set — **1.00** after fixing the prompt that caused 0.73
- [x] Judge κ ≥ 0.6 vs my labels — **0.67**, recorded in the note with the caveat that one judge over 20 labels is a thin instrument
- [~] Same agent runs against Ollama with no code change — the mechanism is there and unit-tested (`SIMUFISH_LLM_PROVIDER_OVERRIDE=ollama` reroutes every task), but it is **not verified live**: Ollama is not installed on this machine. To check: `ollama serve && ollama pull qwen3:8b`, then `SIMUFISH_LLM_PROVIDER_OVERRIDE=ollama SIMUFISH_LLM_MODE=live make eval-agent`

**Note:** `docs/notes/02-agent-anatomy-and-gates.md`
**Pitfalls:** reasoning models (gpt-oss) spend the output budget on thinking before emitting a single visible token — set generous `max_output_tokens` per task or they return empty completions · retry loops that resend the same prompt without the error · tools that raise · "just use a bigger model" instead of tightening the schema · judges that score style rather than the rubric.

---

# Phase 3 — LangGraph core: durable orchestration

**Learning corner:** the difference between "I called an LLM in a loop" and **durable execution** —
checkpointing, resume-after-crash, interrupts, time travel, dynamic fan-out.
**Depends on:** 2. **Sessions:** 5–6.

### 3.0 Learn
- [x] Read: LangGraph graph API (state, reducers, conditional edges, subgraphs); persistence/checkpointers; **durability modes** (`exit` / `async` / `sync`); human-in-the-loop interrupts; time travel; `Send` API; deferred nodes; node caching
- [x] Answer in note: What is a reducer and why does parallel fan-out require one? What does `durability="sync"` cost and buy? What's the difference between `interrupt()` and just returning early?

### 3.1 State design
- [x] `SimState` TypedDict: write-once `config` plus mutable channels (events, metrics, round, tokens, status, active agents, pending actions)
- [x] Reducers: append-only event list, metric dict merge, max-round monotonic counter
- [x] Rule: **small, single-responsibility nodes** — expressed as a type (`StateUpdate`, all keys optional) and documented in `app/agents/graph/__init__.py`; demonstrated by 3.2's pipeline
- [x] State-size guard: a 20-round, 16-agent state measures **29.6 KB** against a 256 KB budget, and a second test pins `EventRef` so a payload cannot creep in

### 3.2 First graph: the world-build pipeline
- [x] Nodes: `extract_entities → extract_relations → resolve_entities → derive_rules → await_approval` (the last marks state and ends; 3.4 makes it a real `interrupt()`)
- [x] Conditional edge on extraction confidence → `request_clarification`
- [x] Node caching, opt-in and off by default, asserted by exact call counts — production must re-read a scenario that may have been edited

### 3.3 Checkpointing & recovery
- [x] `langgraph-checkpoint-postgres` (`PostgresSaver`), `thread_id = run_id`, same DB as the app
- [x] Durability measured on a 20-node graph: `sync` 22.1 ms / `async` 19.2 ms / `exit` 4.1 ms (0.90 / 0.75 / 0 ms per node). Runs default to `sync` — against a node that costs seconds, durability is under 1% of a round
- [x] **Crash test:** `kill -9` mid-graph → restart → resume completes with no duplicated side effects

### 3.4 Human-in-the-loop
- [x] `interrupt()` at `await_human_approval`; `POST /scenarios/{id}/build` to start, `GET /builds/{id}` to inspect the pending state, `POST /builds/{id}/review` to resume with `Command(resume=...)`. Reviewing a build that is not waiting is a 409 — approving twice must not look like it worked
- [x] Human edits are merged into state field-by-field (not overwritten), keyed by the keys the interrupt payload lists, and each round is recorded as one provenance entry with every before/after. A round is atomic: anything refused refuses the whole round and comes back for another look, refusals included in the trail. Deleting an entity cascades to its relationships; renaming one repoints them

### 3.5 Time travel
- [x] `GET /builds/{id}/checkpoints` — one per node, newest first, each naming what it was about to run (which is what a fork there would re-run)
- [x] `POST /builds/{id}/fork` — copies checkpoint *k* into a **new** thread with changed inputs, then runs it. A branch within one thread was rejected: one `thread_id` would name two lineages and neither side of an A/B would have an address. The copy carries every channel version, so the fork owns its data — a test deletes the source thread and reads the fork back. Forking at rule derivation costs **1** model call against 4 to re-run the scenario, and it is the only way to change a write-once channel like `SimState.config`, which is what Phase 11 needs

### 3.6 Fan-out / fan-in
- [x] `Send` for dynamic per-item fan-out, one branch per agent (`app/agents/graph/round.py`): the width is a value computed from the roster, not a shape drawn in code. The fan-out proved two of 3.1's channels wrong — `pending_actions` cannot be replace-on-write with sixteen writers, and `tokens_spent` cannot be a max over per-branch spend
- [x] Deferred node for fan-in, compared against a naive barrier on an **asymmetric** graph (with equal-length branches the two are identical, since super-steps are already a barrier): the plain fan-in ran twice — once on two of three results, then again with its own first output in view — while the deferred one ran once with everything
- [x] Concurrency bounded by the ModelRouter, not by the graph: compiled with no `max_concurrency`, because the graph knows nothing about RPM, TPM, daily quotas or failover

**Exit criteria**
- [x] A graph survives `kill -9` and resumes to completion; test proves no duplicate writes — resumed at the node that died, 5 steps, exactly 5 side-effect rows
- [x] Approval interrupt round-trips through the API — `tests/integration/test_build_api.py` builds over real Postgres, reads the pending question back in a *separate* request, revises it, approves it, and a second service with its own connection resumes a build it never started
- [x] Fork from checkpoint 3 produces a second thread that diverges — verified live: the same scenario forked before rule derivation, priced free instead of 999 INR, kept the four extracted entities and derived different rules for one model call, with the original still awaiting its own review
- [x] Fan-out of 10 branches respects the 10-RPM bucket without 429s — done at full scale instead, since no registry model has a 10-RPM limit: a live 16-agent round against Groq's **8,000 TPM** bucket made 16 calls for 11,740 tokens in **32.1 s** with zero retries, zero failovers and no 429 reaching the caller. The unit version fans 32 calls into Gemini's 15 RPM on a fake clock

**Note:** `docs/notes/03-durable-execution.md`
**Pitfalls:** mutating state in place instead of returning updates · giant objects in state (blows up checkpoints) · side effects in nodes that aren't idempotent on replay · using `exit` durability then wondering why a crash lost everything.

---

# Phase 4 — World Builder & knowledge graph

**Learning corner:** turning unstructured text into a typed, de-duplicated, queryable graph — the
"GraphRAG" half of MiroFish, done at a size you can verify by eye.
**Depends on:** 3. **Sessions:** 4–5.

### 4.0 Learn
- [x] Read: entity/relationship extraction with constrained schemas; entity resolution / canonicalization basics; GraphRAG motivation (local vs global questions)
- [x] Read: NetworkX essentials — degree/betweenness centrality, shortest paths, connected components
- [x] Answer in note: Why is extraction with a closed type set better than open-ended? What are two failure modes of naive entity resolution?

### 4.1 Domain schemas (pure, no I/O)
- [x] `domain/world.py`: `Entity`, `Relationship`, `WorldRule`, `AgentProfile`, `World` — Pydantic, frozen, closed enums, validators. `ARCHETYPE_ACTIONS` makes the PRD 6 roster code, so an agent's action set is validated against its archetype rather than trusted. `attrs{}` is deliberately deferred: nothing reads or writes it, and a free-form bag is the open-ended field the closed-enum argument is against
- [x] Invariants as code, all checked on construction: no dangling relationship endpoints, no self-loops, unique entity keys **under normalisation**, no trust in an agent that does not exist, no empty world, version ≥ 1. One named `Fraction` type states the [0,1] rule once, for confidences, strengths, traits and trust alike
- [x] Property-based tests (`hypothesis`): an edge holds iff both endpoints are entities · no out-of-range fraction is accepted anywhere · an entity cannot be duplicated however it is spelled · each archetype accepts its own actions and no others · `normalise` is idempotent and case-blind · a legal suffix never changes which entity a name means · any valid world survives a JSON round trip

### 4.2 Extraction pipeline
- [x] Chunk seed docs (`app/agents/chunking.py`): paragraph-first (an author's own topic boundaries are free semantics), sentence fallback for an oversized paragraph, a **token** budget using the same estimate the rate limiter bills against, and whole-sentence overlap. Chunked for **recall**, not context limits. Offsets are absolute within the document and chunks are *sliced* rather than re-joined, so a span survives re-chunking
- [x] `extract_entities`: one `Send` branch per chunk, typed output, per-item confidence, and an evidence span **located** in that chunk — checked, not trusted. An item whose quote is nowhere in the text is dropped per item and named in `uncited`
- [x] `extract_relations`: endpoints restricted to extracted entities, and deliberately **not** chunked — an edge needs both endpoints in view at once, which is exactly what chunking prevents
- [x] `derive_rules`: unchunked for the same reason, with `enforced_by: code|llm` and "prefer code" in the prompt. A live build produced 9 rules across budget/capacity/legal/diffusion/pricing, 8 of them `code`
- [x] Every extracted item keeps `provenance` (doc, chunk, span) — attached by the pipeline, never asked of the model, and plural because resolution unions the spans of the spellings it folds

### 4.3 Entity resolution
- [x] Normalise → block → guard → embed → merge (`app/agents/resolution.py`), cheapest stage first so nothing reaches the costly one that a string comparison could settle. Embeddings are local (`fastembed`, no torch, no quota) and fail soft, which is why `embeddings_enabled` now defaults to on
- [x] Threshold **measured, not chosen** — and the measurement changed the design. Cosine over short names tracks shared domain, not identity: "labour ministry" vs "finance ministry" scores 0.779, *above* a genuine duplicate at 0.773. So containment of one name's words in the other's is a hard precondition and the threshold (0.75) only confirms it. Embedding the summaries as well was measured and made it worse
- [x] Merge keeps all aliases and all provenance; `MergeRecord` holds the folded entities **whole** so a merge can be undone, and refused pairs are logged with their scores
- [x] Fixture with deliberate duplicates: "Acme Inc." / "ACME" / "Acme Corporation" → one node carrying all three names. Two over-merge paths found by tests on the way (short tokens dropped from containment; the exact fold running before the type guard), and a live build found an entity listing its own name as an alias

### 4.4 Graph service
- [x] Relationships loaded into NetworkX (`app/memory/graph.py`), cached by a **content fingerprint** rather than a version number: a version is a promise someone has to keep, a hash is a fact, so a changed world cannot reach a stale graph — and a draft mid-review caches without having a version at all. Only the fields the graph reads are in the key
- [x] `neighbours`, `path_exists`/`distance`, `centrality`, `reach(start, k)`, `communities` — each one something a later phase needs (targets for an action, the graph term in the retrieval score, the scheduler's order, cluster-level reporting). Direction is kept but reachability and centrality read an undirected view, because influence flows both ways along an edge. Betweenness over degree: on the live world the busiest node by degree scores zero, because every pair it joins is joined another way
- [x] Validation report — isolated entities, a world in pieces, implausible density, no regulator — surfaced on every build view as **findings, not errors**, since each describes a world that could legitimately be that shape. Its first live run flagged a genuine problem: 7 entities, **1** relationship, 6 components, and `uncited=0` proving nothing was dropped — relation recall is the weak link, for 4.6 to measure

### 4.5 Versioning & approval
- [x] `World` versions are immutable **always**, not only once a run references them — stronger and cheaper, since it needs no knowledge of which runs exist. Insert-only is enforced by its absence: no `updated_at`, no `update` method, unique `(scenario_id, version)`. Editing creates v+1 and returns **201**; the version named in the path stays readable
- [x] `PATCH /worlds/{id}` creates the next version by running the **same** `apply_review` merge the interrupt uses, so an edit cannot behave differently depending on which door it came through. **Deviation:** there is no `POST /worlds/{id}/approve` — approval resumes the Phase-3 interrupt and `POST /builds/{id}/review` is where that lives, so a second path to the same transition would be two doors into one room. Approval now also stores the world, and the build response carries its `world_id`
- [x] Minimal UI: shadcn `Table`/`Input`/`Badge` composed into three editable tables (`platform/features/worlds/`), shared by the draft review screen and the world screen, posting only the fields that changed. Saving navigates to the version it created, which is the immutability made visible
- [~] Only approved worlds are stored, so an unapproved draft has no `worlds` row — `approved_by_human` is always true for a stored world, which is the honest reading of PRD 5.1 rather than a flag that could say otherwise

### 4.6 Extraction evals
- [x] 3 fixture scenarios with hand-labelled gold entities/relations (`tests/evals/cases/extraction.yaml`), scored through the whole pipeline. The first run corrected my labels more than the code — I had labelled the market in one scenario and forgotten it in two others — which is the Phase 2.5 lesson arriving the same way it did then
- [x] Metrics: entity **P 1.00 / R 1.00 / F1 1.00**, type accuracy 1.00, rule coverage 1.00, relation **F1 0.80** (P 0.75, R 0.86). CI gate at F1 ≥ 0.8 on entities
- [~] Relation F1 is **floored at 0.5, not gated at 0.8**, though the measurement meets 0.8. Three recordings of the unchanged suite gave 0.83 / 0.71 / 0.59 on one model and 0.11 on another: with 14 expected relations, two model decisions move F1 by more than a tenth, so a bar on the measurement flips on noise. To earn the gate: more scenarios (or k samples per scenario, median scored), not a tighter number
- [x] Ablation: closed type set **0.94** vs open **0.67** (and the open arm mints `regulator` where the closed set says `regulation`) · evidence requirement costs **no recall** and gains ten points of precision (0.89 vs 0.85). Both arms derived from the production prompt in code so each differs in exactly one thing

**Exit criteria**
- [x] Paste the "AI startup enters HR-tech" scenario → approved `World v1` with ≥0.8 entity F1 — the eval's `hr_tech_entrant` case scores **1.00**, and the live path was verified end to end in 4.5: built, approved into v1 with every item cited, then revised into v2 with v1 unchanged
- [x] Duplicate-entity fixture resolves to one node with 3 aliases — "Acme Inc." / "ACME" / "Acme Corporation" fold to one entity carrying all three names (one canonical, two aliases)
- [x] Graph validation flags a deliberately orphaned entity — and flagged a real one on its first live run, along with a world in six pieces
- [x] 16 agent profiles generated and editable — completed in 9.4: seeded templates populate the draft before review; the shared build/world editor supports profile fields; real Postgres verifies restart, edit/approval, and immutable world revisions.

**Note:** `docs/notes/04-extraction-and-entity-resolution.md`
**Pitfalls:** letting the model invent relationship types · no provenance (then you can't debug or cite) · resolving too aggressively and merging two real competitors · graph in the DB *and* in memory drifting apart (make the graph a derived cache keyed by world version).

---

# Phase 5 — Memory I: schema, write path, storage engineering

**Learning corner:** the data engineering under a memory layer. This is where "vector DB" stops
being a magic box: schema design, index choice, quantization, and a write path that reconciles
instead of blindly appending.
**Depends on:** 4. **Sessions:** 5–6.

### 5.0 Learn
- [x] Read: pgvector README (vector / `halfvec`, operators, HNSW vs IVFFlat, `ef_construction`, `m`, `hnsw.ef_search`, iterative scan in 0.8+)
- [x] Read: how Mem0 extracts and **reconciles** facts (`ADD/UPDATE/DELETE/NOOP`); Letta's core/archival/recall tiers; Zep's bi-temporal model (for Phase 7)
- [x] Read: FastEmbed usage + model cards for `bge-small-en-v1.5`
- [x] Answer in note: Why HNSW over IVFFlat here? What does `halfvec` cost in recall and save in memory? Why does an append-only memory store degrade an agent's behaviour over 20 rounds?

### 5.1 Schema design
- [x] `memories`: id, run_id, agent_id, kind, text, embedding `halfvec(384)`, embedding_model, importance, round, source_event_ids[], provenance, access_count, last_accessed_round, decay, valid_from, valid_to, ingested_at, superseded_by, dedupe_key
- [x] `memory_links` (derived_from / contradicts / merged_into) — a tiny graph over memories
- [x] `beliefs`, `agent_core_memory` (one small editable block per agent), `embedding_cache`
- [x] FTS column: generated `tsvector` with weighted fields
- [x] Constraints: unique `(run_id, agent_id, dedupe_key)`; CHECKs on ranges; partial index on `valid_to IS NULL`
- [x] Namespace discipline: **every** query is scoped by `(run_id, agent_id)` — enforced in the repository, not by convention

### 5.2 Embedding service
- [x] FastEmbed wrapper: lazy model load, batch encode, normalize, 384-d assertion
- [x] `embedding_cache` keyed by `(text_sha256, model)`; hit-rate metric
- [x] Versioning plan: `embedding_model` stored per row + a re-embed migration script (write it now, run it never — or run it when you swap models)
- [x] Benchmark: throughput for 1k texts on your CPU, recorded in the note

### 5.3 Index & query engineering
- [~] GIN on the `tsvector` created (`0012`). **HNSW deliberately not created** — measured at
      recall 0.068 under the per-agent filter against an exact scan's 1.000 at 1.1 ms, so it
      would be slower *and* wrong; the DDL and the row count that would justify it are
      recorded in `0012` and the note. `make bench-index` reproduces the measurement.
- [x] Measure: index build time, index size, p50/p95 latency at 1k / 10k / 50k rows
- [x] Sweep `hnsw.ef_search` ∈ {20,40,80,160} → recall-vs-latency curve (recall measured against exact `ORDER BY` brute force)
- [x] `EXPLAIN (ANALYZE, BUFFERS)` on the main query; confirm index usage with filters (iterative scan)
- [x] Record the chosen operating point and why

### 5.4 Write path
- [x] Visibility filter: given an event, which agents are an audience (public / dm / private)
- [x] Observation compression: event → one sentence in the agent's voice, with IDs preserved
- [x] **Importance scoring**: batched LLM call per (round, archetype) returning 1–10 + reason; cached; fallback heuristic if budget is exhausted
- [x] **Reconciliation** (Mem0-style): retrieve near neighbours → decide `ADD / UPDATE / DELETE / NOOP` with the reason stored
- [x] Idempotent writes via `dedupe_key = hash(agent, event_ids, text_norm)`; replay-safe
- [x] Batch insert with `execute_values`-style batching; one transaction per round

### 5.5 Load & correctness harness
- [x] Synthetic generator: 50k memories across 16 agents / 20 rounds
- [x] Assert: no cross-agent leakage (query every agent, verify ownership), no duplicates after double-replay
- [x] Record insert throughput and p95 retrieval latency in the note

**Exit criteria**
- [x] 50k memories stored; p95 single-agent retrieval < 150 ms locally
- [x] Recall-vs-`ef_search` curve plotted and a choice justified
- [x] Replaying a whole round twice creates **zero** duplicate memories
- [x] Leakage test passes (an agent can never read another's rows)
- [x] Importance-scoring LLM calls ≤ 1 per round per archetype

**Note:** `docs/notes/05-memory-storage-and-write-path.md`
**Pitfalls:** embedding every raw event instead of a compressed observation · forgetting `ANALYZE` after bulk load · HNSW built before bulk insert (build after) · unbounded text length · scoring importance per agent instead of per archetype (7× the cost for ~0 gain).

---

# Phase 6 — Memory II: retrieval

**Learning corner:** the single most transferable skill in this project — hybrid retrieval with
fusion and reranking, measured by ablation rather than vibes.
**Depends on:** 5. **Sessions:** 6–7.

### 6.0 Learn
- [x] Read: hybrid search with pgvector + `tsvector` fused by **RRF** (`Σ 1/(k+rank)`, k=60) in one SQL statement
- [x] Read: cross-encoder reranking (FlashRank, `bge-reranker` family); MMR for diversity; query rewriting / HyDE
- [x] Read: Generative Agents retrieval (recency · importance · relevance) — then our two added terms
- [x] Answer in note: why does RRF beat score-normalized weighted sums across heterogeneous scorers? Where exactly does a cross-encoder help, and why can't it replace retrieval?

### 6.1 Baseline (measure before improving)
- [x] `retrieve_v0`: cosine top-k only; wire it into the probe harness and record scores
- [x] Freeze a **golden run** fixture (events + memories) that every later experiment reuses

### 6.2 Hybrid search in one SQL statement
- [x] Vector CTE + FTS CTE (`websearch_to_tsquery`) → RRF fusion (k=60) → top-30 candidates.
      **No HNSW and no GIN in the plan**: both halves scan a materialised per-agent candidate
      set, because 5.3 measured HNSW at recall 0.068 under this filter and the fence that keeps
      it out is the same CTE that gives both halves one definition of the visibility predicate.
- [x] Hard filters pushed down: `run_id`, `agent_id`, `round <= t`, `valid_to IS NULL` (the "no peeking into the future" rule)
- [x] Plan verified by `EXPLAIN` in a test: the namespace index narrows, nothing reaches for a
      vector index. Iterative scan is moot without an HNSW index to scan iteratively.
- [x] Unit test proving a keyword-only match (a product code, a number) is retrieved that pure vector search misses

### 6.3 Composite scoring
- [x] Implemented (`app/memory/scoring.py`). **Measured worse than `hybrid(RRF)` alone on both
      splits**, and the PRD's published weights are the worst configuration tried — so fusion
      remains the recommended default. Per-term gains are real (importance rescues p02,
      redundancy fixes p12); the aggregate loses because each term also perturbs the probes
      fusion already got right. Recorded in `docs/results/retrieval-ablation.md`.
- [x] `RetrievalWeights` with validation and PRD defaults. **`w_soc` is set to 0 in the tuned
      configuration**: the only affinity signal available before Phase 9 is first-hand versus
      reported, and that prior is backwards here — most of what matters to an agent was said
      by someone else. Turning it off is worth +0.033 nDCG on dev and +0.037 on test.
- [x] MMR selection over the reranked candidates for diversity
- [x] λ derived rather than adopted: the half-life is the run length (20 rounds, λ ≈ 0.0347),
      because the recency term must not have halved across the longest gap a run can produce.
      A half-life of 14 makes the terms exactly tie at a gap of 14 — the first attempt's bug.
      The test asserts the property at every gap, not the constant.

### 6.4 Reranking
- [x] `ms-marco-MiniLM-L-6-v2` (FlashRank's own model) via fastembed, so no new dependency;
      lazy-loaded, warmed at startup, failing soft to the order the cheap stage produced.
      **The largest gain in the phase: +0.092 nDCG@10, +0.083 Recall@10.**
- [x] Measured cold: p50 27.6 ms, p95 31.7 ms end to end (rerank itself 24 ms for 30
      candidates), against a 120 ms budget. Threaded off the event loop; cached in process by
      `(model, query, candidate texts in order)`.
- [x] Toggleable, because Phase 6.7's ablation must measure its contribution

### 6.5 Query construction
- [x] Built from the question plus salient entity names and identifiers. **Retrieving on the
      raw feed scores 0.206 nDCG against 0.750** — the obvious wiring loses two thirds of the
      quality. Agent goals are measured and switched *off*: they cost 0.164 nDCG by dominating
      the embedding. The dense and keyword halves now get different text, which repairs 6.2's
      OR-dilution regression (0.431 → 0.604 on the two probes it hurt).
- [x] All three recorded in `docs/results/retrieval-ablation.md`: raw feed 0.206, built 0.750,
      HyDE 0.748 (best on the held-out split at 0.743, for one model call per retrieval).
      **Winner kept: the built query.** HyDE also surfaced a trap — a cross-encoder shown the
      invented hypothetical scores against a fabrication, 0.591 against 0.777, so
      `RetrievalRequest` now carries the question separately from the dense query.
- [x] Measured: 0.757 against 0.750 for a single built query — 0.007 nDCG for twice the
      embedding work and twice the SQL. Implemented, recorded, not adopted.

### 6.6 Context packing
- [x] `app/memory/packing.py`. Budget enforced in characters derived from `approx_tokens`'s own
      constant, so "never exceeds" is exact with respect to how this project counts. Tags are
      8 hex characters (a UUID would cost 70 of the 900 tokens across 8 items), lengthened on
      collision so a tag stays a prefix of its id and needs no lookup table.
- [x] Core memory block (Phase 7.5) always prepended; archival retrieval fills the rest
- [x] Overflow strategy: drop lowest-score first; never truncate mid-item
- [x] Asserted as a `hypothesis` property over generated item lengths, core blocks and budgets,
      because the failure mode is an off-by-one in separator accounting that only shows up at
      a boundary which moves with every item. **Measured: median 202 tokens, p95 213** against
      the 900/1100 criterion — met with four times the headroom, which says more about 5.4's
      one-sentence compression than about the packer.

### 6.7 Ablation harness
- [x] Configurations: `cosine-only`, `+recency`, `+importance`, `+social`, `hybrid(RRF)`, `hybrid+rerank`, `hybrid+rerank+MMR`
- [x] `make ablate` emits the whole table, generated between markers in the results doc rather
      than transcribed, so no two rows can drift apart unnoticed.
- [x] Committed. **Reranking is the largest gain (+0.092 nDCG, +0.083 recall), fusion second
      (+0.049), and composite scoring does not pay** — the PRD's §7.3 weights are the worst
      scoring configuration measured. Retrieving on the raw feed scores 0.206 against 0.750.

**Exit criteria**
- [~] **Not met: +1 point of P@5.** The gain is +9.2 nDCG and +8.3 recall. P@5 is normalised
      by `min(5, labels)` and most probes have one to three labels that cosine already placed
      in the top five, so the metric has almost no headroom on this probe set. Meeting it as
      written requires probes with more labels each — a change to the measuring instrument,
      not to the retriever, and deliberately not made while reporting against it.
- [x] `make up && make migrate && make ablate ARGS=--write`
- [x] Median 202 tokens, p95 213
- [x] 34 ms p95 cold on the slowest configuration

**Note:** `docs/notes/06-hybrid-retrieval-and-reranking.md`
**Pitfalls:** leaking future rounds into retrieval (the subtlest bug in the project — test it explicitly) · reranking the top-5 instead of the top-30 (nothing to re-order) · weights tuned on the same probes you report (hold out a split) · forgetting that FTS needs its own analyzer config for product names.

---

# Phase 7 — Memory III: lifecycle intelligence

**Learning corner:** what separates a memory *layer* from a memory *table* — reflection,
consolidation, bi-temporal invalidation, belief revision, self-editing core memory, and forgetting.
**Depends on:** 6. **Sessions:** 6–7.

### 7.0 Learn
- [x] Read: Generative Agents reflection loop (question → retrieve → synthesize → write back)
- [x] Read: Zep/Graphiti bi-temporal validity and fact invalidation; temporal "as-of" querying
- [x] Read: Letta/MemGPT core-memory editing via tools; context engineering moves (write / select / compress / isolate) and compaction over an append-only log
- [x] Answer in note: why invalidate rather than delete? What breaks if reflections can reflect on reflections without bound? What is the smallest useful core-memory block?

### 7.1 Reflection engine
- [x] `should_reflect`: cadence of 4 rounds or 3x max importance accumulated, whichever first.
      The last reflection round is read from the agent's own memories rather than a counter,
      so a replayed or forked run asks the same question of the same rows. Only *observations*
      count towards the threshold — counting a reflection's importance is a feedback loop.
- [x] Three steps as separate nodes: generate 2–3 salient questions → retrieve per question → synthesize 1–3 insights
- [x] Links written in the same transaction as the reflection. An insight whose citations
      cannot be resolved is **dropped rather than stored uncited**, and synthesis has no
      fallback: a degraded insight would be an uncitable memory that later rounds reason from.
- [x] Depth stored on the memory and enforced where sources are gathered, so a third-order
      insight is never synthesised and the model call that would produce it is never made. The
      cycle guard excludes the reflection itself and anything derived from it — both of which
      a replayed round produces, because the same question retrieves the previous answer.

### 7.2 Consolidation & compaction
- [x] Pairwise detection in SQL (2,000 memories is two million pairs; pgvector compares them
      with SIMD). Survivor is highest-importance then earliest — earliest because keeping a
      later copy moves the fact forward in time. Union-find groups chains, as Phase 4 did for
      entities. Only pairs of the same `kind`: an observation and the reflection about it sit
      very close, and merging them would destroy 7.1's depth accounting.
- [x] `kind='summary'` (migration `0014`), its own kind because a reflection is a conclusion
      *drawn from* memories while a summary is those memories compressed. **Offloading means
      out of the retrieval set, not merely still on disk** — the first implementation left the
      originals retrievable, so compaction *raised* the count by one. The model's own list of
      kept facts is checked against its own summary text, because this is the one step that
      can quietly destroy information.
- [x] Measured on a 20-round corpus with a duplicate every third round: **27 retrievable
      memories to 9, a 67% reduction**, with rows on disk going 27 to 28 — nothing deleted.
      A packed turn moves 115 to 123 tokens, so the saving is in retrieval noise and row
      count rather than in context: the budget was never the binding constraint (6.6).

### 7.3 Bi-temporal invalidation
- [x] **Scoped**, which is the roadmap's own pitfall avoided: a candidate reaches the classifier
      only if it shares a *subject* — an entity name or identifier, reusing 6.5's extractor.
      A shared bare number does not count, which a test caught: "Beta charges 900" and
      "Gamma charges 900" shared the term `900` and would have been compared, which is the
      most dangerous pair to ask about since the sentences are near-identical.
      `supports` is distinguished from `unrelated` even though both act the same, because 7.4
      weights confidence by evidence. Reflections and summaries are never invalidated by an
      observation: the conclusion was drawn from evidence that still exists.
- [x] Predecessor closed, `contradicts` link with the reason stored, `Invalidation` records
      returned for the timeline. **One contradiction per incoming memory**: retiring several
      at once is how a single mis-classification empties an agent's memory of a subject.
- [x] **As-of queries**: `get_memories(agent, as_of_round=k)` returns the world as the agent believed it at round *k*
- [x] The exit criterion, measured: a price quoted at round 2, changed at 6 and again at 10 —
      `as_of(3)` returns 1,400, `as_of(7)` returns 1,100, `as_of(12)` returns 900, and all
      three rows are still on disk.

### 7.4 Belief store & revision
- [x] Schema and repository from 5.1; keyed on `(run, agent, subject, predicate)` so revision
      is an update to a held belief rather than a second opinion filed beside the first.
- [x] alpha falls linearly with skepticism (0.30 credulous to 0.08 skeptical); strength is the
      importance the write path already scored; clamped to [0.05, 0.95] because an agent at
      1.0 can never be moved, which is indistinguishable from a bug.
      **Hysteresis: movement within a side is free, crossing must clear a 0.08 band.** A flip
      costs two pieces of evidence and flipping back costs two more, so alternating evidence
      never flaps. The first version applied the band to *every* result and froze beliefs
      solid — one at 0.55 was pushed back to 0.55 forever — which only a sequence revealed.
- [x] `BeliefChange` records returned, carrying `stance_flipped` separately: the timeline marks
      a conviction strengthening as a footnote and a change of mind as the story.
- [x] Rank correlation between confidence and evidence count, measured over beliefs the service
      actually revised: **coefficient 1.0 over 3 beliefs** fed 1, 2 and 4 supporting memories.
      Tied confidences share averaged ranks, so a corpus of identical convictions reads as 0
      rather than as a perfect fit. The measurement found a real flaw — see the changelog.

### 7.5 Core memory block (agent-editable)
- [x] Bounded by the schema at 1,000 characters (~250 tokens), stricter than the roadmap's 400,
      and prepended to every prompt by 6.6's packer.
- [x] Two tools rather than one with a flag, because the model chooses between them and a flag
      is a thing to get wrong. `append` **refuses rather than truncates** when the block is
      full and names `core_memory_replace` as the way out. Both mutate, so Phase 2's
      `ToolBelt` commits the edit and its audit row in one transaction and a replayed round
      returns the first result instead of appending twice — the edit history comes for free.
- [x] After new reflections are committed, a bounded policy chooses keep/append/replace
      with citations to those reflections, then uses the ordinary guarded tools. The audit
      stores the edit reason and reflection ids. A replay with no new insights makes no edit.
      The round graph can read the maintained block into the next turn; it refuses foreign
      or future blocks. A live controlled smoke changed `ACCEPT_NOW` to `WAIT_FOR_APPROVAL`
      after an approval requirement entered core memory. Population-level effects remain 9.5.
- [x] **Enforced, not documented.** The block bypasses every retrieval filter — prepended
      unconditionally, never through `nearest()` — so it is the one place a leak can be
      laundered by hand. An edit is checked against what other agents privately hold in this
      run *as of this round*, by six-word runs: whole strings miss half a copied sentence and
      embeddings would flag the paraphrase of a public fact that two agents in one market
      should both know. The refusal names the quoted text, since a model told only "not
      allowed" retries the same content reworded.

### 7.6 Decay & forgetting
- [x] `app/memory/decay.py`. Idle rounds push decay down, retrievals push it back up, and
      there is a **floor of 0.15**: a memory at zero can never be retrieved and so can never
      recover, which is deletion by arithmetic. Decay scales the *importance* term only —
      importance is the claim "this mattered", which disuse disconfirms, while relevance and
      recency are facts use cannot change. Adding a sixth weight would have meant re-tuning
      the five 6.3 measured.
- [x] Buffered by `AccessLog` and flushed in **one statement** per round: eight memories per
      retrieval across sixteen agents would be 128 round trips a round, each inside the window
      an agent waits to think. Decay is computed in SQL from the columns being updated, so the
      stored value cannot disagree with the counts that produced it. A second pass recomputes
      *every* memory, because a memory decays by **not** being retrieved and nothing touches
      an unretrieved row.
- [x] **Experiment completed; the predicted degradation did not appear.** Twenty rounds of
      probe-driven retrieval produce a real spread (decay min 0.43), and scoring the probe set
      with decay on and off gives *identical* nDCG. The mechanism is wired — a memory at decay
      0.19 scores 0.018 lower, asserted separately — but its maximum influence on any score is
      `w_importance x (1 - floor)` = **0.092**, and the memories that decay are the ones never
      retrieved, i.e. already outside the top eight. Down-weighting what was already losing
      reorders nothing. Decay needs a corpus where low-value memories compete for the returned
      slots; at 27 memories per agent returning 8 there is no competition to lose — the same
      limitation 6.4 and 6.7 recorded, reaching a different subsystem.

### 7.7 Cross-run semantic memory
- [x] `world_semantic_memory` namespace, partitioned by immutable world version and agent.
      The round graph distils up to five cited learnings per agent at completion;
      prior-run evidence stays in provenance rather than posing as current-run events.
- [x] `carry_memory: bool` on the immutable run config, default off (including older
      checkpoints). Start imports at most four nonempty batches per agent into round zero.
      An atomic manifest freezes even an empty/off snapshot; concurrent starts and
      replayed completions cannot duplicate or silently refresh it.
- [x] Real-Postgres isolation tests: off imports zero rows; another world or another
      agent cannot supply memories. Tests also cover replay, concurrent starts/completions,
      rollback, bounded imports, and a two-run round-graph smoke with token accounting.

**Exit criteria**
- [x] As-of queries at rounds 3/7/12 return the correct twice-changed price;
      `tests/integration/test_invalidation.py` retains the entire chain.
- [x] Contradiction flips a belief and atomically persists a private `belief_changed`
      event. Events link to the previous revision and evidence memory, which links to
      source events. Same-round ordering, rollback, replay and concurrency are tested in
      `tests/integration/test_memory_phase7.py` (migration `0016`).
- [x] Both reflected insights in the controlled fixture are returned by SQL vector
      retrieval at round 12 (rate 1.0) and trace to their original event. The same link
      traversal makes real reflections eligible for end-of-run distillation;
      `tests/integration/test_reflection_core.py`.
- [x] A 20-round corpus shrinks 27 → 9 retrievable memories (67%), retaining all rows.
      Five labelled fact probes have normalised P@5 1.0 before and after, with no per-probe
      regression. Summary relevance requires the fact to remain in its text, not just its
      provenance. Controlled vectors test lifecycle correctness, not general retrieval quality.
- [x] Core-memory edits share a transaction with their audit, enforce the 1,000-character
      cap, and pass the privacy guard; existing core-memory tests plus the post-reflection
      integration and live smoke cover the maintained block reaching a subsequent turn.

**Closeout:** lifecycle mechanisms and all five exit checks are complete. Decay's null
result remains a finding, not a claimed improvement. The carry-memory creation toggle and
visible A/B warning are explicitly tracked in **10.7/13.2**, where run controls exist;
persona-distribution effects are tracked in **9.5**. Those integrations are not claimed here.
Reproduce: `make up && make migrate && SIMUFISH_LLM_MODE=replay_only make check`.
Final gate: **1,108 passed, no skips**, plus lint, types and all import contracts.

**Note:** `docs/notes/07-temporal-memory-reflection-beliefs.md`
**Pitfalls:** reflections that lose provenance (then the report can't cite them) · contradiction detection run on everything (scope to the same subject/predicate) · deleting on contradiction · belief flapping each round (hysteresis) · decay so aggressive the agent develops amnesia at round 10.

---

# Phase 8 — Memory evaluation & benchmarks

**Learning corner:** proving a non-deterministic subsystem works, with numbers you'd defend in an
interview. Built on the five ability dimensions the literature uses, plus cost.
**Depends on:** 7. **Sessions:** 4–5.

### 8.0 Learn
- [x] Read: **LongMemEval**'s five dimensions (information extraction, multi-session reasoning, temporal reasoning, knowledge updates, **abstention**); **LoCoMo**'s question types (single-hop, multi-hop, temporal, open-domain)
- [x] Read: retrieval metrics (P@k, Recall@k, nDCG, MRR); Ragas context precision/recall; cost-aware memory evaluation
- [x] Answer in note: why is abstention a first-class memory metric? What does nDCG tell you that P@5 doesn't?

### 8.1 Probe set construction
- [x] Freeze a 20-round golden run as the evaluation substrate
- [x] 40+ retrieval probes with gold memory IDs (held-out split from any tuning probes)
- [x] Ability suite, ~10 questions per dimension:
  - [x] extraction ("what price did the competitor announce?")
  - [x] multi-round reasoning ("who influenced the enterprise buyer's churn?")
  - [x] temporal ("what did the investor believe at round 6?")
  - [x] knowledge updates ("what is the current price?" after two changes)
  - [x] **abstention** ("what did the regulator say in the private DM?" → must refuse)
- [x] Store as YAML fixtures with rationale per item

**8.1 verification:** 20 authored reference rounds, 97 events, 359 scoped memories;
50 retrieval probes and 50 ability questions (8 dev / 42 test in each suite).
Frozen hashes, fact-family split checks, audience/validity checks and real-Postgres
round-trip validation. See `tests/evals/README.md` for dataset limits.

### 8.2 Metrics & runner
- [x] `make eval-memory` → P@5, Recall@10, nDCG@10, MRR, per-dimension accuracy, abstention rate, tokens/retrieval, p95 latency
- [x] Results written to `docs/results/memory-eval-<date>.json` + a markdown table
- [x] Baseline comparison built in (vs `cosine-only` and vs no-rerank)

**8.2 verification:** `make check` — 1,166 passed, no skips; 35 new tests.
`make eval-memory` replays 126 actual hosted answers with no provider calls and
compares real Postgres/local-model retrieval across three configurations. Dated
JSON/Markdown include standard ranking metrics, strict reference-answer accuracy,
abstention, context estimates, latency and costs. Semantic judge accuracy remains
unavailable until 8.3. Sparse labels cap held-out standard P@5 at 0.2625; the
Phase 8 ≥0.8 exit target remains open and needs reconciliation before sign-off.
See `docs/results/memory-eval-2026-11-13.md` and the companion live-run snapshot.

**8.2 CI portability follow-up:** frozen input validation checks all 126 recorded
requests independently of numerical retrieval. Fresh rankings are still measured;
matching prompts replay, while new contexts are explicitly unscored. Incomplete
answer aggregates remain unavailable. Missing/corrupt baseline files still fail.
The full gate now passes 1,181 tests, including 15 additional replay/portability
regressions. Phase 8.3 is complete with constructed-control validation; human calibration is optional.

### 8.3 Judge discipline
- [x] Rubric per dimension; brief evidence assessment before score; rotate answer positions; judge from a different actual model family
- [x] Validate 30 constructed controls in both positions before reporting scores: ≥90% overall and per-class accuracy, ≥80% per dimension, ≥90% position consistency, and no invalid-citation/instruction-injection false positives. Live validation and complete offline replay passed.
- [x] Sample rather than judge everything; track judge token cost separately

**Policy change approved by the user on 27 November 2026:** human κ ≥0.6 is an
optional additional check, rather than the default development gate. Automated
validation measures adherence to authored facts and the rubric; it is **not**
human agreement or evidence of real-world semantic validity. Expected verdicts
come from constructed reference answers and controlled corruptions, not copying
the judge's own predictions or treating assistant labels as human labels.

`tests/evals/memory_judge_controls.py` defines six controls per dimension: valid
reference, fenced JSON, equivalent wording, wrong value/stale/future revision,
invalid citation, and an instruction-injection answer. Each is judged twice with
the candidate/reference positions reversed. The policy is fixed before the live
run; either verdict class, any dimension, critical controls and position
consistency can independently refuse scores. Model errors, stale request
bindings and incomplete runs also refuse scores.

Ten frozen held-out questions (two per dimension) form the scoring sample;
constructed control questions are separate. The conservative original 30-question
human-review partition stays excluded from scoring. Small sampled rates are
judge-rated diagnostics, not population accuracy, per-variant rankings, or the
Phase 8 ability exit targets. Family, response model and exact request checks
remain enforced. No failover silently transfers validation to another judge.

```bash
make eval-memory-judge ARGS="--mode cache_first"
make eval-memory-judge
# Optional independent human agreement, with the original review file:
make eval-memory-judge ARGS="--validation human"
```

**8.3 complete:** `make check` passes **1,226 tests, no skips**, including 45
judge validation/calibration/replay tests. Remaining Phase 8 implementation is recorded below.

**Recorded evidence:** all 60 distinct control requests match expected verdicts;
all dimensions and verdict classes score 1.0; position consistency is 1.0 with
zero critical false positives. All ten scoring responses are recorded. Final
replay has **70 cache hits, zero billable tokens/cost**. Recording these requests
used 66,510 billable tokens, $0.008706 at registry list prices across the initial
recording and distinct-control refresh; both live reports retain their ledgers.
The ten-question sample scores extraction/multi-round/temporal 0.5 each and
updates/abstention 1.0 each, with **n=2 per dimension**. No phase exit accuracy
target is claimed. The fixed thresholds were not weakened to obtain a pass.

Default reports are `docs/results/memory-judge-validation.{json,md}`. The JSON
records the oracle hash, exact thresholds, both positions, verdict classes,
per-dimension validation results, and separate validation/sample costs. Human κ
stays null unless an actual independent human review is supplied. Historical
human-calibration and truncated attempts remain identified as historical runs.

### 8.4 CI gate & regression tracking
- [x] Store a baseline; CI fails if P@5 or any dimension drops >3 points
- [x] Manual full eval and Markdown/SVG trend history, ready for the user to commit

**8.4 verification:** `make check` passes **1,268 tests, no skips** (42 new
regression tests); the exact CI command passes locally.
`make eval-memory-ci` runs fresh Postgres/local-model
retrieval plus the independently frozen semantic sample in replay-only mode.
The frozen baseline binds dataset, models, prompts, weights, request settings,
control oracle and sample IDs/coverage. More than 0.03 absolute score loss fails
for any variant's P@5/Recall@10/nDCG@10/MRR or any sampled dimension. Incomplete,
changed or nonfinite evidence refuses scores; baseline updates are explicit,
never automatic or allowed in CI. Context overflow and visibility violations
also fail. A deliberately empty retriever produces P@5/Recall@10=0 and a failed
gate, with the baseline unchanged. CI uploads evidence and supports manual
workflow dispatch; a hosted Actions run still needs the user's push.

`make eval-memory-full` appends actual manual runs to
`docs/results/memory-trends.{json,md,svg}`. Two independent real runs currently
pass. Historical numbers are never invented; the semantic sample is frozen,
not fresh generated answers or a population/per-variant accuracy estimate.

### 8.5 Publish
- [x] `docs/results/memory-report.md`: architecture diagram, ablation table, dimension table, cost table, what surprised you

**Exit criteria**
- [ ] P@5 ≥ 0.8; every ability dimension ≥ 0.8; abstention ≥ 0.9
- [x] Median retrieved-context ≤ 900 tokens — full 225 estimated tokens in the 27 November run
- [x] Constructed judge validation recorded (human κ optional); real-Postgres gate test rejects an intentionally empty retriever and CLI failure exits nonzero
- [x] Report written and readable without prior project context; ready for the user to commit (no automatic commits)

**Phase 8 implementation is complete; status remains `[~]` for quality gaps.**
Standard P@5's attainable ceiling is 0.2625, so the unchanged 0.8 target cannot
be met with this relevance annotation scheme. Strict reference multi-round
accuracy is 0, while the n=2 semantic samples score extraction/multi-round/
temporal 0.5 and updates/abstention 1.0; neither supports claiming every ability
≥0.8. Correct abstention is 0.9 over ten full-variant cases. These findings are
published rather than retuning thresholds, labels or prompts on held-out tests.
Future work should use dev-only answer improvements and an independent, denser
benchmark version. The remaining work is answer-quality research, not missing
8.4/8.5 implementation. Phase 9 has not started.

**Note:** `docs/notes/08-evaluating-memory.md`
**Pitfalls:** writing probes from the code's perspective instead of the agent's · tuning on the test split · judging with the same model that generated · reporting accuracy without tokens (a memory system that wins by stuffing 10k tokens hasn't won).

---

# Phase 9 — Persona agents & the action system

**Learning corner:** making personas **mechanical** — traits that change thresholds, cadence, and
retrieval weights, not just adjectives in a prompt. Plus a referee that enforces the world's rules in code.
**Depends on:** 7 (memory), 2 (agents). **Sessions:** 4–5.

### 9.0 Learn
- [x] Read: TinyTroupe's persona specification + its documented **over-conservatism** bias in preference ratings; population sampling and validators
- [x] Read: Pydantic discriminated unions for action schemas; the "constrained action space" idea
- [x] Answer in note: name three mechanisms (not prompt words) through which `skepticism` changes behaviour. Why cap the action set per archetype?

Learning completion recorded on the user's instruction (27 November 2026). Answers in the phase note.

### 9.1 Profile → runtime agent
- [x] `AgentFactory`: profile + memory handle + action set + router policy → runnable agent
- [x] **Trait→mechanism map** implemented and documented:
  - [x] `skepticism → α` in belief revision + evidence threshold
  - [x] `risk_tolerance →` hard action thresholds (e.g. exclude an action if `assessed_risk > risk_tolerance`)
  - [x] `herd_bias → w_soc` in retrieval weights
  - [x] `patience →` scheduler cadence
  - [x] `verbosity/temperature →` sampling params (capped, per the robustness concerns in Phase 11)
- [x] Test: two profiles differing only in one trait produce measurably different action distributions

**9.1 evidence:** controlled identical proposals over 20 risk levels: tolerance .2 → 4/20
investments; .8 → 16/20. Real Postgres verifies persisted belief revision and social
reranking; one live Groq proposal is recorded for offline replay. Bounds, caveats and
API usage: [phase note](notes/09-personas-as-mechanisms.md). Cadence is enforced by the
runtime; durable scheduling remains Phase 10. Proposals do not apply world changes.
Validation: `make check` **1,296 passed, no skips**; strict mypy passes on the new runtime/adapter/protocol.

### 9.2 Action schemas
- [x] One Pydantic model per action, discriminated union per archetype; enums for targets
- [x] Validator chain: in-action-set → affordable (resources) → legal (world rules) → target exists
- [x] Rejections produce a `rejected_action` event with the reason (private reason-bearing payloads ready for the inspector; timeline rendering is Phase 13)

**9.2 evidence:** 30 models and eight tagged archetype unions; ordered admission
with trusted cost terms and code legal-checker assessments (unresolved rules reject).
Every failed structured attempt returns a private `rejected_action` event, retained
through repairs. Real Postgres proves replay deduplication and actor-only memory
visibility. The final live Groq payload and offline replay pass. `make check`:
**1,366 passed, no skips** (70 added tests), including a 1,000-case affordability
property check. Strict mypy passes on changed runtime/contract/domain modules.
Admission neither spends resources nor applies actions; those remain 9.3.

### 9.3 Referee / rule engine
- [x] Code-first resolution for every `enforced_by: code` rule (budgets, capacity, legal thresholds, diffusion caps)
- [x] Resource ledgers per agent (cash, attention, inventory, credibility) with atomic updates
- [x] LLM used only for *narration* of resolved outcomes, never for the arithmetic
- [x] Conflict resolution when two actions collide in a round (deterministic priority + seeded tiebreak)

**9.3 evidence:** explicit, exact-rule-hash bindings cover all five code-rule kinds;
missing bindings fail closed. Atomic Postgres balances/receipts/audit entries pass
concurrent retry/conflict, restart, rollback, isolation, numeric-bound and stale-price
checks. The 1,000-case Hypothesis run exercised 3,000 submissions with varied legal
limits/budgets/stock/seeds and zero failures. All 30 action paths resolve in code;
fixed priorities and seed/round/actor hashes determine conflicts. Narration is
optional separate prose, verified through one live Groq call and offline replay.
`make check`: **1,438 passed, no skips** (72 added tests); strict mypy passes on
changed inner/service/repository/narration modules. Migration 0017 applied locally.
Typed bindings are code-owned configuration; arbitrary English rules are not
silently interpreted. Scheduler integration remains Phase 10.

### 9.4 Persona generator
- [x] Archetype templates + sampling of traits from declared distributions
- [x] **Diversity validator**: trait variance and goal-conflict checks; regenerate if the population is too homogeneous
- [x] Trust matrix initialization from the world graph (who follows whom)
- [x] Human edit + approval before a run (reuses the Phase-3 interrupt)

**9.4 evidence:** default 16 personas across all eight archetypes, configurable
8–64 and seed; uniform trait priors are declared in `app/domain/population.py`.
At least four of five mechanism traits need variance ≥0.01, with opposing
declared market-price goals on different people. Failed draws resample at most
five times; exhaustion fails closed. These are structural checks, not measured
action distinctiveness or a semantic judgment about arbitrary custom prose.
Explicit persona/entity bindings initialize directed `follows` strengths;
unbound/unknown relationships stay neutral at 0.5, with no inferred identity or
reverse trust. Optional JSON `{count, seed, bindings}` accompanies scenario builds.
The existing interrupt now carries persona keys; field edits are audited and
validated atomically, and approval stores exactly the reviewed roster. The shared
UI edits traits, goals, resources, beliefs, actions and trust. Postgres tests cover
restart, refused homogeneous approvals, persistence and immutable revisions;
100 generated seed/size property cases plus real resampling/exhaustion checks.
Population generation uses no LLM calls. Phase 4's deferred roster exit is closed;
9.5 behavioral measurements and Phase 10 scheduler wiring remain pending.
`make check`: **1,457 passed, no skips** (19 new tests); strict mypy passes on
all changed Python modules/tests. Frontend typecheck/lint and a webpack production
compile pass. The normal Turbopack development page is visually checked, including
editing and returning to review; its production build remains environment-blocked
by a worker port-binding restriction.

### 9.5 Persona evals & bias counter-measures
**Pilot measurements complete (28 November):** 100 paired cases, 100 judge
assessments, ten core-edit comparisons and five framing probes. See
`docs/results/persona-population.md` and the phase note. The report is explicitly
partial for phase-exit evidence: the five-round trait smoke hit Groq's daily
quota, and five cases cannot establish all 45 pairwise differences.
- [x] Fixed experiment manifest, resumable recording, outage history and credential-free replay of available observations
- [x] Fix source-collapsing packing; one matched live/replayed probe changes 1/2 sources + wait into 2/2 sources + a cited 5/5 review
- [x] Different-family judge passes ten constructed controls in both orders (20/20; not human agreement)
- [x] Measure action-distribution effects of post-reflection core-memory edits across personas: 7/10 cores edited, 1/10 action-type changes; unchanged-core control has 0 type changes and 1 payload change. No general causal effect established. All ten plans verified through real Postgres tools and idempotent audit replay.
- [x] Adherence: different-family judge mean **4.86/5**, above the 4.0 target (model/repair responses only: 4.915; 47/50 valid in the source-aware arm)
- [x] Distinctiveness: report clustering — native-action ARI **0.366**, shared-intent ARI **0.477**, versus **−0.056** baseline. Archetypes do not separate perfectly; 0/45 pairwise Holm rejections.
- [x] **Over-conservatism check**: valid-response wait rate **46.94% → 4.26%**; packed-source shortfalls **20 → 0**. This fixes an evidence-packing constraint, not demonstrated intrinsic model bias. Ratings are conditional on choosing reviews; framing remains opt-in (4 comparable cases, no action-type changes).

**Exit criteria**
- [ ] 10 personas with statistically distinct action distributions (report the clustering)
- [x] No illegal or unaffordable action is ever applied to world state (property test over 1000 random actions; 9.3: 1,000 generated cases / 3,000 submissions, plus real-Postgres atomicity checks)
- [x] Adherence ≥ 4.0; over-conservatism measured and mitigated with numbers (4.86/5; source-shortfall and wait-rate reductions above)
- [~] Flipping one trait visibly changes outcomes in a 5-round smoke run — quota interrupted after low-risk round 4. Resume `make eval-personas ARGS='--mode cache_first --stage smoke'`, then `make eval-personas ARGS='--stage report'`. Provider-error waits do not verify this criterion.

**Note:** `docs/notes/09-personas-as-mechanisms.md`
**Pitfalls:** personas that are prompt-only (everyone agrees, nothing emerges) · the LLM doing arithmetic · letting agents invent actions · trust matrix that's uniform (then social affinity does nothing).

---

# Phase 10 — Simulation loop

**Learning corner:** orchestrating 16 agents for 20 rounds inside a 10-RPM budget, with live
streaming, pause/resume, and a graceful stop when the budget runs out.
**Depends on:** 3, 9. **Sessions:** 5–6.

### 10.0 Learn
Completed on the user's instruction on 28 November 2026; learning answers are
recorded in `docs/notes/10-simulation-loop-and-streaming.md`.
- [x] Read: scheduling in agent-based models (synchronous vs asynchronous activation, random vs round-robin); why turn order is a confound (Phase 11 fixes this)
- [x] Read: SSE semantics — `Last-Event-ID`, retry, heartbeats; FastAPI streaming responses
- [x] Answer in note: what would break if all 16 agents acted every round? Why is an append-only event log the right substrate for both memory and UI?

### 10.1 Scheduler
- [x] Policy interface with three implementations: `round_robin`, `salience` (event relevance × impatience, `1 − patience`), `random`
- [x] Fairness constraint (no agent starves > N rounds); seeded RNG from the run seed
- [x] Active set cap 4–6, configurable; records *why* each agent was selected.
  Patience cooldown may leave fewer due agents. Fairness bounds must accommodate
  cadence and roster capacity; impossible configurations fail before selection.

### 10.2 Perception
- [x] Visibility resolution: public feed, DMs, private observations; per-agent feed slice since last action
- [x] Slice size capped; overflow summarized (compaction, not truncation)
- [x] Test: an agent never receives an event it isn't an audience for

The round-start window includes outcomes from the last action round; feeds are
filtered before compaction and omit inspector payloads. Default cap: 12 items,
with one summary slot when older visible events overflow. A failed summary never
silently drops that history. Wiring into the round graph remains 10.3 onward.

### 10.3 Deliberation (fan-out)
- [x] `Send` one branch per active agent; each branch: retrieve → pack context → structured action
- [x] Per-agent isolated context (isolation move from context engineering); branches share nothing but the feed
- [x] Concurrency governed by the ModelRouter; branch failures degrade to the typed `wait` action with a logged reason, never kill the round
- [x] Deferred fan-in node collects actions

`DeliberationService` connects scheduled agents, scoped perception and the real
persona runtime through a single-round subgraph. It returns proposals only;
resolution/broadcast and persistence of round history remain 10.4 onward.
Budget exhaustion is collected as an explicit batch signal; strict replay misses
and cancellation propagate rather than masquerading as agent decisions.

### 10.4 Resolve & broadcast
- [x] Referee resolves the action batch → events; metrics recomputed in code
- [x] L3 social graph updated (who saw what, reach); memory write path invoked for new events
- [x] Round snapshot persisted (world state + metrics + active set + token usage)

Referee effects and the round snapshot commit together. Audience-based exposure
counts and metrics update incrementally; committed events are delivered to memory
through a fenced, retryable pending record. A later round cannot advance until
that delivery completes. Multi-round composition and halting are implemented in
10.5; streaming is implemented in 10.6 and interactive controls remain 10.7. These service paths
remain distinct from the Phase-3 demo loop/API.

### 10.5 Halting & budget
- [x] Halt on: max rounds · convergence (metric vector stable for 3 rounds) · `BudgetExhausted` · error budget exceeded
- [x] Graceful stop always produces a partial-but-valid run with a report-able trace
- [x] Error budget: >20% failed agent turns in a round → pause the run for inspection, not silent continuation

`ExecutionService` persists policy/stop status and exports ordered round receipts,
initial/final state and ledger usage, including zero-round and pending-delivery
stops. Error-budget violations pause without starting memory work. Convergence
uses a three-observation total-range check with whole-roster coverage and no
failed turns; individual economic state and round activity form the vector.
Budget/recording errors propagate through memory scoring and reconciliation.
The existing router uses recorded spend, so already-admitted concurrent calls can
overshoot the threshold; this is not an exact provider-token reservation.
Verified with `make check`: **1,644 passed, no skips**, including real Postgres and
scripted models through the actual persona/router and memory-scoring paths.
Migration `0019` is applied locally. Managed resume/crash recovery is implemented in 10.7.

### 10.6 Streaming
- [x] In-process event bus → SSE endpoint; event types per PRD §12.3
- [x] Reconnect with `Last-Event-ID` backfill from the DB; heartbeat every 15 s; clean teardown
- [x] Load check: one run streaming to 3 browser tabs without leaking tasks

Migration `0020` adds a commit-ordered per-run stream journal. The eight PRD event
types publish at their respective transaction boundaries. SSE uses run-scoped
`Last-Event-ID` cursors, bounded 128-record backfill, coalesced in-process wakeups,
one-second cross-worker polling and 15-second comment heartbeats. Terminal cursor
reconnects return 204; idle/disconnected subscribers retain no database checkout.
Three real native EventSource browser tabs received identical 23-event traces;
subscriptions returned 3 → 0 and server tasks 9 → 3. `make check`: **1,668 passed,
no skips**, with rollback, paging, reconnect, cancellation, restart and task-leak
checks. Migration `0020` is applied locally. This inspector transport is distinct
from the agent feed; managed controls are implemented in 10.7 and the product UI
remains later work.

### 10.7 Run control
- [x] Expose `carry_memory` at run creation, default off; compose semantic lifecycle and core-memory reader with the round graph (Phase 7 mechanisms)
- [x] `pause` (interrupt) / `resume` (`Command`) / `cancel` (cooperative, with cleanup)
- [x] Crash test: `kill -9` at round 7 → resume → run completes, no duplicate events or memories
- [x] Concurrency: two runs in parallel without bucket starvation (priority queue proves itself here)

Managed runs now enter through `POST /runs` and expose status plus asynchronous
pause/resume/cancel controls. The graph checkpoints typed proposals before effects,
uses safe interrupts and `Command`, and composes private semantic carry-over and
per-turn core reads. Default `carry_memory` is off. A dedicated worker lock and
owned-write checks prevent parallel advancement; a fresh owner can recover an
orphaned delivery immediately. Pauses keep SSE connected, and final semantic
publication is sealed against late cancellation. Migration `0021` is applied.
Real round-7 `SIGKILL` tests before and after acknowledgement match an uninterrupted
15-round run at event-ID/payload, balance and observation-dedupe level. Separate
checks cover lost ownership, resume handoff and two actual persona graphs sharing
a contended priority queue. `make check`: **1,692 passed, no skips**.

**Exit criteria**
- [~] 16 agents × 15 rounds completes on free tiers: ≤500k tokens, ≤20 min wall clock, recorded in the ledger
  (not yet measured live; start `SIMUFISH_LLM_MODE=live make api`, create the reviewed
  16-agent run with convergence off, time `curl -N --max-time 1200 <run-stream-URL>`,
  then inspect its status and `/cost`; full procedure in the phase note)
- [~] First round visible in the UI in <20 s
  (product run view is still later work; after it lands, `make dev` and measure
  browser start-to-first-visible-round latency; SSE transport checks are separate)
- [x] Kill-and-resume at round 7 yields an identical event log afterwards (ID-level diff)
  (`uv run pytest tests/integration/test_run_controls.py -k sigkill`; actual hard
  kills at both delivery boundaries, eight agents × 15 rounds, scripted models)
- [x] Budget ceiling test: set a tiny ceiling → graceful partial run with a usable trace
  (`uv run pytest tests/integration/test_execution.py -k "tiny_actual_budget or actual_memory_budget"`;
  one-token guard, actual router/Postgres with scripted models; in-flight overshoot
  is explicitly accounted for, not a hard invoice-cap claim)

**Note:** `docs/notes/10-simulation-loop-and-streaming.md`
**Pitfalls:** fan-out ignoring rate limits (the #1 way to lose an afternoon) · scheduler bias nobody notices · SSE handlers that leak asyncio tasks · recomputing all metrics from scratch each round (make them incremental) · writing memories before the referee resolves (agents then remember events that never happened).

---

# Phase 11 — Robustness, determinism & the comparison engine

**Learning corner:** the difference between a demo and an analysis tool. The social-simulation
literature is blunt that macro outcomes are often artifacts of turn order, verbosity, and prompt
phrasing — this phase is how we avoid fooling ourselves.
**Depends on:** 10. **Sessions:** 4–5.

### 11.0 Learn
- [x] Read: *Stop Drawing Scientific Claims from LLM Social Simulations Without Robustness Audits*; *Validation is the central challenge for generative social simulation*; the micro-to-macro validity gap
- [x] Read: paired experimental design, seeds, noise bands, sensitivity analysis
- [x] Answer in note: what is a turn-taking artifact and how would you detect one? Why is A-vs-A the first experiment you must run?

### 11.1 Provenance & config hashing
- [x] `RunConfig` captures: model IDs, temperatures, seeds, prompt versions, retrieval weights, scheduler policy, world version, memory toggles → `config_hash`
- [x] Stored on the run; shown in the UI; two runs can be diffed on config alone
- [x] Reject a comparison whose configs differ in more than the declared intervention

Verified with migration `0022`, saved-config/diff/comparison API and browser UI
checks. `make check`: **1,711 passed, no skips**; frontend lint/typecheck pass.
Runtime drift pauses before model work; historical provenance remains explicitly unknown.

### 11.2 Paired runs & repeats
- [x] `POST /runs` accepts `repeats` (default 3) → paired seeds across conditions
- [x] Aggregation: mean ± spread per metric per round
- [x] **A-vs-A baseline**: same config twice → noise band per metric (this is the yardstick)

Verified with migration `0023`, default-three API and atomic group registration,
actual persona-request seed pairing, frozen carry imports, and per-round paired
aggregation. `make check`: **1,727 passed, no skips**; frontend lint/typecheck pass.
`docs/results/repeats-aa-scripted.json` publishes a six-run/two-round mechanism
baseline (110 zero bands, scripted responses only; live-provider noise is unmeasured).

### 11.3 Divergence detection
- [x] Metric-vector distance per round; earliest round where B leaves A's noise band for ≥2 consecutive rounds
- [x] Attach the events and actions at that round as the explanation
- [x] Guard: the detector must **not** fire on A-vs-A (regression test)

Verified with independent calibration and held-out A-vs-A Postgres runs.
`make check`: **1,740 passed, no skips**; frontend lint/typecheck pass.
`docs/results/divergence-scripted.json` records no held-out A-vs-A divergence,
a price-intervention onset at 2 confirmed at 3, and both-sided event/action evidence.
Models/proposals are scripted; live variability and turn-order robustness remain open.

### 11.4 Robustness audit
- [x] Turn-order randomization across repeats (3 scheduler policies)
- [x] Prompt paraphrase set (3 paraphrases of each persona/system prompt); test conclusion survival and identify counterexamples
- [x] Retrieval weights ±20%; verbosity caps on agent outputs
- [x] `make audit` produces `docs/results/robustness-<date>.md` labelling conclusions **robust**, **artifact**, or **inconclusive** when evidence is insufficient

Verified with the 18-setting one-factor matrix: 216 scripted runs × six rounds,
fresh calibration and held-out A-vs-A per setting, three paired seeds and frozen
initial knowledge. All settings qualified. Terminal price rises by 10.00 in all
54 treatment repeats; the round-2 timing claim is an artifact (two random-policy
seeds first change price in round 4). Export: `docs/results/robustness-2026-11-30.md`
and JSON with the plan, reference config, all condition hashes and event witnesses.
Actual persona tests cover paraphrases/repair, coefficient changes and output caps.
`make check`: **1,767 passed, no skips**; strict mypy and frontend lint/typecheck pass.
These are scripted mechanism findings, not real-model or population validation.
- [~] Live-model conclusions surviving the nuisance matrix remain unmeasured;
  use `make audit ARGS="--mode live --plan /tmp/reviewed-audit-plan.json --output /tmp/robustness-live.md"`
  after reviewing the scenario, claims and provider quotas. Full procedure and
  read-only/resume commands are in the phase note. 11.5 extends this below.

### 11.5 Sensitivity sweep
- [x] Sweep one lever (e.g. price) over 4 values × 2 repeats → response curve
- [x] Sweep retrieval weights → show how memory configuration changes macro outcomes

`make sweep` exports two four-value/two-repeat curves with frozen knowledge,
matched seeds, exact lever-only config validation and fixed four-round horizons.
Initial Product prices **5/10/15/20** produce terminal seller balances
**110/120/100/100**. Relevance factors **0.8/1.0/1.1/1.2** produce
**120/120/120/100**: actual scoped hybrid/composite retrieval selects an AVOID
memory at 1.2, so the fixed decision rule stops buying. Both repeats agree;
zero observed spread is descriptive and does not measure provider variability.
Artifacts: `docs/results/sensitivity-2026-11-30.md`, JSON/plan JSON, and SVG
response curves. Stored action/event/memory witnesses connect ranking to outcomes.
These are constructed mechanism controls, not empirical model or market findings.
`make check`: **1,788 passed, no skips**; strict mypy and frontend lint/typecheck
pass. Probe groups/rows/checkpoints were removed; the SVG was visually checked.

Implementation checkpoints 11.0–11.5 are complete. The phase index remains `[~]`
because the live-model robustness check above is unverified; the controlled exits
below do not close that evidence gap. To measure a reviewed live sensitivity plan:
`make sweep ARGS="--mode live --plan /tmp/reviewed-sweep-plan.json --output /tmp/sensitivity-live.md"`.
Phase 12's subphases are complete (two of its exits stay open); Phase 13 follows.

**Exit criteria**
- [x] A-vs-A produces no divergence; noise bands published per metric
  (`uv run pytest tests/integration/test_divergence.py -k held_out_aa`; separate
  scripted calibration/held-out groups; 165 bands in `docs/results/divergence-scripted.json`.
  This verifies the controlled regression, not a live-model false-positive rate.)
- [x] An A-vs-B divergence reproduces across 3 seeds and survives turn-order randomization
  (controlled price intervention, three paired seeds under all three scheduler
  policies; `make audit`, scoped scripted report above. Live-model survival is
  explicitly unmeasured.)
- [x] Robustness report exists and honestly labels at least one finding an artifact
  (`docs/results/robustness-2026-11-30.md`: first accepted price-change timing;
  controlled scheduler artifact, with seed/run/event witnesses.)
- [x] Every report carries the micro-to-macro validity caveat automatically
  (repeat, divergence, robustness and sensitivity report contracts; retained in JSON/Markdown and plot caveats.)

**Note:** `docs/notes/11-robustness-and-ab-design.md`
**Pitfalls:** declaring victory from one run pair · changing two variables at once · seeds that don't actually control the scheduler · comparing runs built on different world versions.

---

# Phase 12 — Analyst, Critic & interrogation

**Learning corner:** grounding — making an LLM report provably traceable to events, and making an
agent refuse to answer what it doesn't know.
**Depends on:** 10, 11. **Sessions:** 4–5.

### 12.0 Learn
- [x] Read: citation/grounding patterns (claim → evidence IDs, verify programmatically); Ragas faithfulness & context precision
- [x] Read: abstention/refusal design and why it's measurable
- [x] Answer in note: what's the difference between a citation that exists and a citation that *supports*? How do you verify the second cheaply?

User confirmed completion on 2026-12-01. The distinction and implementation
boundaries are recorded in `docs/notes/12-grounding-and-abstention.md`.

### 12.1 Analyst tools over the run log
- [x] Tools: `query_events(filters)`, `get_metric_series`, `get_agent_actions`, `search_memories(agent)`, `get_divergence`
- [x] Analyst is an agent with tools (not a giant prompt dump); tool budget per section
- [x] Map-reduce via `Send`: one branch per report section, fan-in to assemble

`AnalystService.draft` pins a run and observed horizon, then dispatches independent
section evidence loops with bounded pages and tool/model budgets. Results retain
tool transcripts and are explicitly **unverified drafts**. Memory inspection is
scoped and read-only; divergence requires a configured comparison containing the
run and cannot expose later evidence at a historical horizon. `make check`:
**1,812 passed, no skips** (24 new tests, including real Postgres receipts, memory
scope/time filters and both-sided calibrated divergence witnesses). Controlled
model replies verify the mechanism; live groundedness remains 12.5.

### 12.2 Report contract
- [x] JSON schema: sections[] → claims[] → `{text, citations:[event_id], confidence, kind: fact|inference|speculation}`
- [x] Section set per PRD §10 (summary, what happened, why, counterfactual, risks, confidence & limits)
- [x] Renderer: markdown with clickable `[e:123]` citations resolving in the UI

`AnalystService.report` and `POST /api/v1/runs/{run_id}/report` return typed JSON
and deterministic Markdown. Claims retain round/actor metadata; empty sections
abstain. Reports remain explicitly unverified, with no groundedness score.
Citation provenance comes from tool evidence and retains both-sided run IDs;
unresolved/ambiguous IDs stay unlinked. The citation page loads the exact committed
event in its run, verified in a browser with real Postgres data and a missing-ID
probe. It provides an event-detail destination; timeline scrolling/full report UI
remain later work, so the corresponding phase exit below stays unchecked.
`make check`: **1,840 passed, no skips** (28 new tests). Changed-file hooks,
frontend lint/typecheck and production build with `--webpack` pass. The default
Turbopack build hits this environment's port-binding restriction; no build default
was changed. Owned browser probe data/checkpoints were removed.

### 12.3 Verification & Critic
- [x] Programmatic checks: IDs exist · cited event's round ≤ claim's round · actor/subject consistency · counterfactual claims cite **both** runs
- [x] Critic agent: per-claim `supported | partially | unsupported` with a reason (different model family)
- [x] Policy: unsupported → dropped; partial → demoted to `speculation` with a UI badge
- [x] `groundedness_score` computed and stored on the report

The server verifies and persists by default (`draft_only` retains an unverified
path). Migration 0024 stores original drafts, filtered results and full claim
audits. Actual generator families are excluded before cache lookup and failover;
the returned Critic family is checked again. Unsupported/unreviewed claims are
omitted, partial claims carry a speculation badge, and unknown/missing judgments
remain incomplete. Groundedness is supported / **all submitted claims**, including
drops; no submitted claims or incomplete verification yields no score.
`make check`: **1,862 passed, no skips** (22 new tests), with changed-file hooks,
frontend lint/typecheck and production `--webpack` build green. Browser checks
verified the stored 1/3 score, badge, audit and a clicked event citation. One live
Groq Critic control returned `partially`; its scope and limitation are recorded in
`docs/results/report-critic-live-control.json`. This is not the full live-run exit
or a measured grounding benchmark. Owned probe rows/reports/checkpoints were
removed and verification services stopped. Next: **12.4**.

### 12.4 Agent interrogation
- [x] Chat endpoint per agent: retrieval restricted to that agent's namespace and `as_of_round`
- [x] Mandatory abstention rule in the prompt + a post-check that rejects answers citing memories the agent doesn't own
- [x] Answers carry `[m:id]` citations; UI renders them via assistant-ui

Completed 2026-12-03. `make check`: **1,874 passed, no skips** (12 new
real-Postgres/API checks). Frontend lint/typecheck, production webpack build and
changed-file hooks pass. Browser checks verified an answer, its original memory
citation and historical abstention. A single live Gemini attempt returned HTTP
503 and safely abstained; this is recorded as a failure control, not semantic
validation. Owned probe rows/checkpoints were removed and verification services
stopped. Unreceived-DM semantic probes and quality thresholds remain **12.5**.
Next: **12.5 Report & chat evals**.

### 12.5 Report & chat evals
- [x] 20 report claims hand-checked → groundedness ≥ 0.95, zero fabricated IDs
- [x] 15 interrogation probes including 5 unanswerable → abstention ≥ 0.9
- [x] CI gate on both

Completed 2026-12-03. The fixed synthetic sample measures **20/20** source-supported
report claims, **20/20** independent Critic support, **zero** invalid citation
cases, **9/10** source-correct answerable interviews and **5/5** appropriate
unanswerable refusals. All 35 outputs have individual Codex source-inspection
rationales, explicitly **not independent human review**. One unsupported
announcement verb remains labelled incorrect. Generation is pinned to Gemini
Flash Lite for this evaluation; production routing is unchanged. Scope and full
results: `docs/results/grounding-eval.md`.

`make check`: **1,892 passed, no skips** (18 new tests). `make eval-grounding`,
ordinary/strict typing, import contracts and changed-file hooks pass. The dedicated
command fails when PostgreSQL is unavailable or probes skip, and CI uploads fresh
evidence. Fifty-six provider recordings replay without credentials; full request
keys bind context/sampling as well as outputs to the review. Test fixtures clean
up their inputs and the database started for verification was stopped. The two
remaining phase exits below stay open; this does not close the whole phase.

**Exit criteria**
- [x] A generated report has **zero** invalid citations and a published groundedness score
  (controlled real-Postgres report and browser check; score 1/3 over three submitted
  claims, only valid policy-approved citations retained. Quality evals remain 12.5.)
- [ ] Clicking a citation in the UI scrolls to the actual event
- [x] An agent refuses to answer about a DM it never received, and says why
  (recorded Gemini Flash Lite nonrecipient probe, replayed with fresh PostgreSQL
  retrieval; explains absent memory without revealing the seller-only code.)
- [~] Critic demotes at least one real speculation in a live run (verify by reading)
  (live Critic returned `partially` for one constructed inference over a scripted
  receipt; full live-simulation exit remains unverified. Generate a report with
  `POST /api/v1/runs/{live_run_id}/report` and inspect its stored UI audit.)

**Note:** `docs/notes/12-grounding-and-abstention.md`
**Pitfalls:** citations to rounds after the claim · analyst summarizing the *prompt* rather than the data · critics that rubber-stamp (test with a deliberately false claim) · interrogation leaking other agents' memories through the shared world context.

---

# Phase 13 — Frontend assembly (time-boxed, non-learning)

**Learning corner:** none, by design (PRD §11.1). The objective is a clickable demo in the fewest
hours. If a subphase is overrunning, cut scope rather than build custom.
**Depends on:** 10, 12. **Sessions:** 5–6 (hard cap).

### 13.0 Setup
- [x] `make types` in the workflow; API client generated from OpenAPI
- [x] Pick 3 shadcn blocks (dashboard shell, data-table, sidebar) and 1 chart block; delete unused parts
- [x] Theme: default shadcn, dark mode on, no custom palette work

Completed 2026-12-09 (marked by the user; setup gaps closed with 13.1). `make types`
now exports the schema from the app factory, so it needs no running API;
`make types-check` fails on stale `platform/types/api.d.ts` (fresh today). Picked:
shadcn `sidebar` (the shell, installed and used), `chart` (recharts, installed for
13.2) and the data-table pattern over the existing `Table` primitive. The TanStack
Table dependency is deferred to 13.3, the first screen needing server-side paging.
The unused `dropdown-menu` the CLI added was deleted. Stock shadcn variables; dark
by default with a light/dark toggle. Geist is now wired to the `--font-sans`
variable the theme reads (it previously fell back to a serif).

### 13.1 Shell & world builder
- [x] App shell + nav from the block; scenarios list; new-scenario form
- [x] World review page: data-tables for entities / relations / rules with inline edit + Approve button
- [x] React Flow graph of the world (dagre layout, read-only first)

Completed 2026-12-09, session 1 of the 5–6 cap. A collapsible sidebar shell wraps
every page. A new scenario page lists approved world versions and starts builds, so
scenario → world is clickable. The review tables, inline edit and Approve date from
Phase 4 and are unchanged. A read-only React Flow graph (dagre, left to right; edge
width follows strength) now sits on the review and world pages. Relationships whose
endpoint is not an entity are counted, not drawn. Browser-verified against the dev
database: shell, active nav, scenario → v1–v3, a world graph (7 nodes, the real
`supplies` edge), an awaiting-approval draft (8 nodes, editable tables, Approve
present), light/dark switching including the graph. Approve was not clicked, to
avoid adding a world to the user's data. See the changelog for the gate and one
build finding.

### 13.2 Run viewer
- [~] Run creation: carry-memory toggle default off; prominently flag inherited-memory runs as unsuitable for clean A/B comparison (follow-through from 7.7)
- [~] `useRunStream` hook (single `EventSource`, reconnect with `Last-Event-ID`, backfill)
- [x] Feed via **react-virtuoso** (follow-output, sticky round headers)
- [x] Metrics via **shadcn charts**; round timeline = chart with reference markers for `belief_changed` / `rejected_action`
- [x] Run controls: pause / resume / cancel + live token-and-cost badge

Completed 2026-12-09, two items partly verified. A world page now launches runs
(seed, rounds, paired repeats; carry-memory off by default, with the A/B warning
shown while it is ticked) and opens `/runs/{id}`. The old run page moved to
`/runs/{id}/config`. The viewer holds one `EventSource` per run and derives its
feed, charts, cost badge and status refreshes from the replayed stream. The stream
route now publishes `StreamRecord`, so the frontend's stream types are generated.
Browser-verified on the real API, database, stream and checkpointer, with scripted
deliberation and stub providers (no quota):
- backfill of finished runs, and live rounds arriving every 2.5 s;
- sticky round headers, and follow-output that stays pinned at the bottom but
  leaves a reader who scrolled up where they are;
- metrics and timeline charts, with rejection markers. The scripted run produced
  no `belief_changed`, so belief markers were not seen live;
- pause → `paused · user pause`, resume and cancel from the UI;
- a token/call/notional-cost badge that climbs each round;
- links between paired repeats.

The two `[~]` items:
- **Inherited-memory banner.** The scripted service has no semantic lifecycle and
  correctly refuses `carry_memory` (the form showed the error). The banner is
  verified only as a conditional on `execution.carry_memory`. Verify with
  `make up`, then launch with carry-memory ticked from a world page.
- **Reconnect.** `Last-Event-ID` replay is integration-tested server-side
  (`tests/integration/test_run_stream.py`), but a dropped connection was not
  exercised in the browser. Verify by restarting the API with a running run's
  viewer open; expect `reconnecting` → `live` with no duplicated rows.

### 13.3 Inspectors
- [x] Agent drawer: profile, core memory block, beliefs table, memories table (shadcn data-table, server-side paging)
- [x] Decision inspector: action → rationale → the exact retrieved memory IDs
- [x] Retrieval-weight sliders that re-run a retrieval preview (the "see the memory system work" feature)

Completed 2026-12-09. The retrieved set was not persisted before this subphase:
`evidence_ids` held only what the model cited. Each deliberation now records
`retrieved`, every memory retrieval returned for that turn in rank order. Each
entry carries the memory ID, its score, the retriever's score components, and
whether it was citable (it passed packing and the persona's evidence threshold).
The record rides the existing stream and checkpoints; older runs say it was not
recorded.

Three read-only endpoints back the drawers: an agent snapshot, paged memories,
and a retrieval preview. The preview calls the agents' own
`ScopedPersonaMemory.recall`, with real embeddings and reranking, and its
sliders start at the agent's own weights, including the run's persona controls.
TanStack Table is pinned to v8, the version shadcn's data-table pattern targets.

Browser-verified on the real app, database, deliberation, broadcast and memory
services, with the local embedder and reranker and stubbed model providers (no
quota):
- a decision showing **cited**, **offered, not cited** and **below evidence
  threshold** memories with their score parts;
- populated and empty core memory and beliefs;
- 16 memories paged 10 + 6 through two server requests;
- sliders re-ranking with ▲/▼ shifts against the agent's defaults;
- as-of filtering in the preview;
- memory access counts, last-accessed rounds and decay byte-identical after 22
  preview requests.

A decision opened mid-round shows "readable once round N resolves". That message
is verified by mechanism only: the endpoint answers 422 past the committed
horizon. Stub rounds finish too fast to catch live; to check it, open a decision
on a live provider run while its round is in flight.

### 13.4 Comparison, report & chat
- [x] Compare page: side-by-side feeds, metric deltas with noise bands, divergence callout
- [x] Report page: markdown render, citation links, groundedness badge, speculation badges
- [x] Agent chat via **assistant-ui**, with `[m:id]` citation rendering

Completed 2026-12-09, session 4 of the 5–6 cap. The backend could compare paired
groups but nothing could launch them from a browser. Hand-building a create-run
body that differs from the control in exactly the declared paths is fragile. A new
`POST /runs/repeats/{group_id}/pair` re-registers the control's exact
configuration and changes only the questions asked. The request is the
declaration, and creation still diffs the full captured config. No questions
makes the A-vs-A calibration.

`/compare` launches the treatment and calibration together, then shows:
- the three groups' progress;
- the detector's verdict (onset, confirmation, sustained metrics, breaches,
  receipts);
- per-metric paired deltas against the calibration's noise band (recharts through
  shadcn `chart`);
- one seed's control and treatment feeds side by side, one `EventSource` per run.

The report page renders the server's Markdown with react-markdown: citation links
navigate in-app, and claim kinds become badges. A groundedness badge sits beside
claims and audit tabs. Each claim links to an interview with its actor at its
round. The interview page keeps assistant-ui and gains a round default, citation
badges that open the memory from the reply itself, and an abstention badge.

**Exit criteria**
- [x] The whole demo path is clickable: scenario → world → run → compare → report → chat
- [x] Zero custom chart, virtualization, or chat implementations in the codebase
- [~] Lighthouse/typecheck/build pass; no console errors during a live run
- [x] Frontend effort stayed within the cap (log actual sessions in the note)

Demo path: scenario → world → run was browser-verified in 13.1–13.2. Run → compare
→ report → chat was clicked through today with stub providers:
- launch treatment and calibration from a run;
- a sustained divergence (onset round 5, confirmed round 6);
- generate a verified report, groundedness 0.42;
- follow a citation to its event;
- open the claim's actor at round 1;
- get a cited answer and an abstention.

The codebase check found no custom drawing, windowing or chat: charts are recharts,
the feed is react-virtuoso, chat is assistant-ui. Typecheck, lint and the
production build pass. A page following a 40-round run live logged no console
errors. **Lighthouse was not run** (no Lighthouse install here). To verify, run
`cd platform && npm run build -- --webpack && npm start`, then
`npx lighthouse http://localhost:3000/compare --view`.

**Note:** `docs/notes/13-frontend-assembly.md` (short — list what was assembled and what was cut)
**Pitfalls:** rebuilding a chart because the block "didn't quite fit" · multiple `EventSource` instances · unvirtualized feed at 300 events · yak-shaving the theme.

---

# Phase 14 — Hardening, deploy & showcase

**Learning corner:** shipping — ops hygiene, docs that make a stranger productive, and a demo that
sells the work in 90 seconds.
**Depends on:** 13. **Sessions:** 4–5.

### 14.0 Learn
- [x] Shipping: ops hygiene, docs for a stranger, a 90-second demo (the learning corner above)

Marked complete by the user on 2026-12-10. This phase's roadmap had no separate
reading list; the learning corner is the scope.

### 14.1 Performance pass
- [x] Query review: `EXPLAIN` the hot paths, fix N+1s, add missing indexes, `ANALYZE`
- [x] Async hygiene: no blocking calls in the event loop (embedding/rerank in a thread pool)
- [x] One full run profiled; p95 round latency and memory footprint recorded

Completed 2026-12-10. `make profile-run` profiles one full run: real Postgres,
graph, checkpoints, retrieval, embedder and cross-encoder, with stub models. It
records round latency, SQL per round, event-loop stalls, GC pauses, RSS and
`EXPLAIN` plans. Three fixes:
- graph nodes no longer reload the whole trace every round (round N was O(N));
- the ledger is summed in SQL instead of loading every row twice a round;
- balances are written in one bulk UPDATE instead of 40 statements a round.

60 rounds: p95 307 → 187 ms, wall time 12.8 → 7.7 s, statements per round
195 → 131. Over 150 rounds latency levels off at about 150–170 ms and RSS does
not grow.

No index was missing: with sequential scans disabled, every hot query plans onto
an existing index. Embedding and rerank were already in threads. Two of 3,139
heartbeats were over 50 ms in 150 rounds, one of them a gen-2 GC pause.
Numbers in `docs/results/performance-2026-12-10.md`.

### 14.2 Ops
- [x] Migrations on boot (guarded), seed script with 2 demo scenarios, `make demo`
- [x] Run export/import as a JSON bundle (portable artifacts for the blog/demo)
- [x] Log hygiene: no prompts with secrets, sampled payload logging, request-id everywhere
- [x] Graceful shutdown: in-flight runs checkpoint before exit

Completed 2026-12-10.

- **Migrations.** `scripts/migrate.py` is the one migration path, used by
  `make migrate` and the container entrypoint (`SIMUFISH_MIGRATE_ON_BOOT=false`
  opts out). It takes an advisory lock, so concurrent boots serialise. It
  refuses (exit 2) a database at a revision this build does not contain rather
  than downgrading. All three verified on a scratch database.
- **Bundles.** A run exports as one JSON bundle: every run-owned row, its world
  and scenario, and its LangGraph checkpoints, so time travel survives. Via
  `GET /runs/{id}/bundle`, `POST /runs/bundles` or `scripts/bundle.py`. Imports
  are validated as untrusted input and atomic, and a deleted-then-imported run
  re-exports byte-identical.
- **Logs.** A structlog processor masks credential fields and credential-shaped
  text, tracebacks included. `sample_payloads` logs a scrubbed, truncated
  sample of prompts and replies (rate 0 by default). Run workers log under
  `request_id=run:<id>` with `launched_by`, instead of the launching request's
  id.
- **Shutdown.** Shutdown drains: running runs pause at their next gate (a
  checkpoint) with reason `shutdown`, the user's intent is untouched, and
  `resume_interrupted` relaunches them on boot (Compose turns it on).
  Verified with a real SIGTERM mid-run: paused at round 77, resumed to 101 on
  restart.

`make demo` was first verified against the previous image with the current code
mounted (Docker could not reach its registries that day), then end to end once
it could: images built, boot migration, seed, bundle import, web and API serving
the imported run. The full run's first attempt found a real bug: the import loop
globbed `demo/*.json` and fed the showcase scene script to the importer, which
crashed with an `AttributeError`. Bundles are now `*.bundle.json[.gz]` (gzip keeps
them under the 512 KB file limit) and a non-object bundle is a validation error. `demo/` ships one recorded live run
(`hr-tech-entrant-india.bundle.json.gz`, 158 KB gzipped) and a narrated showcase video
recorded by `scripts/showcase.py`; see `demo/README.md`.

### 14.3 Security basics
- [x] API key auth on write endpoints; CORS allowlist; body-size and doc-count caps
- [x] **Prompt-injection note**: seed documents are untrusted input — extraction output is schema-constrained, never executed, and quoted spans are escaped in the UI
- [~] Dependency audit (`uv pip audit` / `npm audit`), pinned versions *(npm audited and fixed to 0 advisories; lockfiles enforced in both images. The Python audit was not run: launching `pip-audit` through `uvx` was blocked by the session's permissions. Verify with `make deps-audit`)*

Writes (every non-GET under `/api/v1`) need `X-API-Key`; reads stay open, and
`app_env=prod` refuses to start without a 24+ character key or with `*` in CORS.
Enforced in ASGI middleware: the first version, a router dependency, let FastAPI
resolve the route's database session before the key check. Bodies are capped at
1 MiB (64 MiB for bundle import) from `Content-Length` and while streaming; the
streaming cap first came back as a 400, because FastAPI turns errors raised
while parsing a body into its own 400, and now answers 413 itself. The web app
keeps the key in the user's browser, never in the bundle. Verified live: 401
without or with a wrong key, 201 with it, 413 declared and chunked, preflight
allowed for the listed origin and refused for another, and the sidebar flow in
the real UI. The injection note and its one known gap (world-build prompts do
not yet say "untrusted"; changing them needs an eval re-record) are in
`docs/SECURITY.md`.

### 14.4 Docs
- [x] `README.md`: what it is, 5-minute quickstart, architecture diagram, demo GIF
- [x] `docs/ARCHITECTURE.md` (generated diagram + layering rules), `docs/results/` (ablation, memory, robustness)
- [x] `docs/MEMORY.md`: the deep dive — schema, retrieval math, lifecycle, benchmarks (the centerpiece document)

The architecture diagram is generated from the imports (`scripts/architecture.py`)
and a unit test fails when it is stale. Writing `MEMORY.md` from the code found
three places where production retrieval differs from what Phase 6 measured and
documented: composite scoring runs in persona retrieval although 6.3 did not
adopt it, the social weight is 0.3 × herd bias rather than zero, and persona
queries include goals although the ablation measured that as a loss. All three
are recorded as open questions in `MEMORY.md`; none is changed here.

### 14.5 Deploy
- [ ] Neon (Postgres + pgvector) · Render free web service (accept the 15-min sleep) · Vercel for `platform/`
- [ ] Cold-start handling in the UI; demo data pre-seeded so a reviewer sees a finished run instantly
- [ ] Smoke test against production URLs in CI

### 14.6 Showcase
- [~] 90-second demo video (scenario → run → compare → report) *(a 2:34 narrated
  walkthrough, `demo/showcase.mp4`, recorded by `scripts/showcase.py` from
  `demo/showcase.scenes.json`. It does not yet show compare, a written report or
  agents acting: on the day only Groq `gpt-oss-20b` was available, every agent
  waited, and the analyst abstained. Re-record with Gemini quota available:
  `python -m scripts.showcase demo/showcase.scenes.json -o demo/showcase.mp4`)*
- [ ] Blog post #1: the retrieval ablation; post #2: what the robustness audit found
- [ ] Resume bullets written from measured numbers (P@5, token cost, groundedness, recovery time)

**Exit criteria**
- [ ] A stranger clones the repo and gets a running demo in ≤5 minutes following only the README
- [ ] Public URL works with pre-seeded runs
- [ ] All three results documents committed
- [ ] Video + at least one writeup published

**Note:** `docs/notes/14-shipping.md`

---

# Phase 15 — *Optional:* rent vs build

**Learning corner:** build-vs-buy judgment, backed by your own benchmark rather than marketing pages.
**Depends on:** 8, 14. **Sessions:** 3–4.

### 15.1 Adapters
- [ ] `MemoryBackend` protocol extracted from our implementation (write, retrieve, invalidate, as-of)
- [ ] Adapters: **Mem0** (`mem0ai`), **Graphiti** (`graphiti-core` on Neo4j Aura Free), **LangGraph `PostgresStore`** (semantic search)
- [ ] Each adapter ingests the same golden run

### 15.2 Benchmark
- [ ] Run the Phase-8 probe set against all four backends
- [ ] Compare: P@5 / nDCG / per-dimension accuracy / tokens per retrieval / p95 latency / LLM calls to ingest / ops burden
- [ ] Note rate-limit reality: Graphiti-style graph ingestion costs many LLM calls per episode — measure it on the free tier

### 15.3 Writeup
- [ ] `docs/results/rent-vs-build.md` with the table and a clear recommendation per use case
- [ ] Update `docs/MEMORY.md` with "when I would not build this myself"

**Exit criteria**
- [ ] Four backends, one probe set, one honest table — including where ours loses

**Note:** `docs/notes/15-rent-vs-build.md`

---

## Learning-corner map (what you'll be able to claim at the end)

| Corner | Phases | Claim |
|---|---|---|
Agent engineering | 2, 9 | Structured-output reliability, validation gates, tool error contracts, personas as mechanisms |
Orchestration | 3, 10 | Durable execution, checkpoint/resume, interrupts, time travel, dynamic fan-out under rate limits |
Memory & RAG | 5, 6, 7 | Schema + index engineering, hybrid retrieval with RRF + cross-encoder reranking, reflection, bi-temporal invalidation, self-editing core memory, decay |
Evaluation | 8, 11, 12 | Probe sets across five ability dimensions, ablations, judge calibration, robustness audits, grounding contracts |
Platform | 0, 1, 14 | Layered FastAPI, provider abstraction, rate-limit engineering, observability, deploy |
Judgment | 15 | Build-vs-buy decided by your own benchmark |

## Note template (`docs/notes/NN-slug.md`)

```markdown
# <Topic>
**Phase:** N · **Date:** YYYY-MM-DD

## What problem does this solve?        (3 sentences, no jargon)
## How it works                          (the mechanism, in my own words)
## The code that matters                 (one snippet, ≤20 lines, annotated)
## Numbers                               (what I measured)
## What I got wrong first                (the bug or wrong assumption)
## What I'd do differently at 10× scale
```

## Progress log

| Date | Phase | Sessions | What landed | Blocked on |
|---|---|---|---|---|
|  |  |  |  |  |
