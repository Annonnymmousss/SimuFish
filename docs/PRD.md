# SimuFish — Product Requirements Document

**Version:** 0.1 (draft for approval) · **Date:** 2026-10-16 · **Owner:** Jatin
**Status:** Idea + architecture approved pending review → roadmap next

---

## 1. One-paragraph summary

SimuFish is a **multi-agent scenario simulator with a persistent memory layer**. You describe a
situation in plain language ("a new AI startup enters the Indian HR-tech market at ₹999/seat"),
and the system builds a small world out of it: typed entities, relationships, hard rules, and
**12–18 agents** (customers, competitors, investors, influencers, regulators, journalists). The
agents then live through 10–20 rounds — they observe a shared event feed, retrieve their own
memories, update beliefs, and take actions from a constrained action set. You can re-run the same
world with one variable changed (price, launch order, regulation) under the **same random seed**
and diff the outcomes. An Analyst agent writes the final report where **every claim cites real
event IDs** from the run.

It is deliberately a **miniature** of [MiroFish](https://github.com/666ghj/MiroFish): same five-stage
spine (graph build → world setup → simulate → report → interrogate), but 15 agents instead of
thousands, a memory layer we **build ourselves instead of renting**, and a strict zero-cost stack.

---

## 2. Why this project

### 2.1 Learning objectives (the real product)

| # | Capability to internalise | Where it gets exercised |
|---|---|---|
| L1 | Agent anatomy: goals, beliefs, tools, constrained action space, structured output | Persona agents, Pydantic action schemas |
| L2 | Orchestration graphs: state machines, conditional edges, fan-out/fan-in, human-in-the-loop, interrupts | LangGraph simulation loop + supervisor |
| L3 | Durable execution: checkpointing, resume-after-crash, time travel | LangGraph `PostgresSaver` per run |
| L4 | **Vector RAG memory that is not a chatbot history**: write path, importance scoring, hybrid retrieval, reflection, decay, namespacing | The `memory/` package (§7) |
| L5 | Knowledge graph as context: entity/relationship extraction, graph-aware retrieval | World Builder + graph-affinity boost |
| L6 | Multi-agent emergence: scheduling, turn-taking, information diffusion, belief revision | Simulation loop (§8) |
| L7 | Evaluation & observability of non-deterministic systems | LangSmith traces + eval harness (§13) |
| L8 | Cost/rate-limit engineering on free tiers | Model router, token budget, pacing |
| L9 | Production shape: modular FastAPI, durable execution, streaming, typed contracts | §12 |
| — | **Frontend is NOT a learning goal.** It is assembled from off-the-shelf components; see §11.1 | §11.1, §12.2 |

**Exit bar:** after SimuFish, I can design and defend an agent memory layer for any new agentic
product without reaching for a managed memory SaaS by default.

### 2.2 Resume value

A reviewer can open one URL and see: a live simulation streaming, a relationship graph, two runs
compared side-by-side, and a cited report. The defensible talking points are the **memory
retrieval math**, the **A/B determinism design**, and the **grounded-citation report contract** —
not "I used LangChain".

### 2.3 Non-goals

- Not a forecasting product; we never claim predictive accuracy. Output is *structured
  hypothesis generation*, and the UI says so.
- No thousands of agents, no real social-media ingestion, no paid infrastructure.
- No fine-tuning, no RL, no voice/video.
- Not a general chat app. The chat surface exists only to interrogate a finished world.

---

## 3. Users and core jobs

Single persona: **the operator** (me, a reviewer, or a founder/PM/strategy analyst).

| Job | Flow | Done when |
|---|---|---|
| J1 Build a world | Paste a scenario + optional seed docs → review auto-extracted entities, rules, agent profiles → edit → save | A versioned `World` exists and is human-approved |
| J2 Run it | Pick world + intervention + rounds + seed → watch rounds stream in | A `Run` with full event/action/memory trace is persisted |
| J3 Compare | Clone a run, change exactly one variable, run again → diff view | Metric deltas + divergence point are visible |
| J4 Understand | Read the Analyst report, click any citation to jump to the event; ask an agent "why did you churn?" | Every claim is traceable to events and memories |

---

## 4. Product scope (v1)

### 4.1 In scope

1. **World Builder** — scenario text (+ up to 5 pasted docs) → entities, relationships, world rules, agent profiles.
2. **Agent engine** — persona agents with goals, beliefs, traits, trust network, memory, limited action set.
3. **Simulation loop** — 10–20 rounds, scheduler-selected active agents, deterministic referee, event feed.
4. **World viewer** — social feed, agent profile drawer (incl. live memory + belief inspector), relationship graph, round timeline, metric charts.
5. **Scenario comparison** — paired runs, metric diff, divergence detection, side-by-side feeds.
6. **Analyst agent** — grounded report with inline citations; verified post-hoc.
7. **Agent interrogation** — chat with any agent after the run; it answers only from its own memory.
8. **Observability** — every LLM call traced; per-run token/cost ledger.

### 4.2 Explicitly deferred (post-v1 backlog)

Multi-user auth · public share links · scenario marketplace · >20 agents · Graphiti/Neo4j swap-in
(becomes a *comparison experiment*, §7.8) · streaming report regeneration · mobile layout.

---

## 5. Core concept model

```mermaid
flowchart LR
  S[Scenario text + seed docs] --> WB[World Builder<br/>entities · relations · rules · personas]
  WB --> W[(World v1)]
  W --> R1[Run A<br/>baseline]
  W --> R2[Run B<br/>one variable changed]
  R1 --> SL[Simulation loop<br/>10-20 rounds]
  R2 --> SL
  SL --> EV[(Events · Actions · Memories · Beliefs)]
  EV --> CMP[Comparison engine]
  EV --> AN[Analyst agent]
  CMP --> RPT[Grounded report + diff]
  AN --> RPT
  EV --> CHAT[Interrogate any agent]
```

### 5.1 Domain objects

| Object | Key fields | Notes |
|---|---|---|
| `Scenario` | id, title, prompt, seed_docs[] | Raw user input |
| `World` | id, scenario_id, version, entities[], relationships[], rules[], agent_profiles[], approved_by_human | Immutable once a run starts |
| `Entity` | id, type (`company\|product\|market\|regulation\|channel`), attrs{}, summary | Nodes of the knowledge graph |
| `Relationship` | src, dst, type (`competes_with\|regulates\|invests_in\|follows\|supplies`), strength 0-1, notes | Edges; also used for retrieval affinity |
| `WorldRule` | id, kind (`budget\|capacity\|legal\|diffusion\|pricing`), expr, enforced_by (`code\|llm`) | Code-enforced where possible |
| `AgentProfile` | id, archetype, name, goals[], traits{}, initial_beliefs[], resources{}, action_set[], trust{agent_id→0-1} | Frozen persona definition |
| `Run` | id, world_id, intervention{}, seed, n_rounds, model_config, prompt_version, status, token_ledger | A/B unit |
| `Round` | run_id, index, world_snapshot{}, metrics{} | Snapshot per tick |
| `Event` | id, run_id, round, actor_id, type, payload{}, visibility (`public\|private\|dm:[ids]`) | **The citation unit** |
| `Action` | id, event_id, agent_id, name, args{}, rationale, retrieved_memory_ids[] | Auditable decision |
| `Memory` | id, agent_id, run_id, round, kind (`observation\|reflection\|belief\|semantic`), text, embedding(384), importance, source_event_ids[], last_accessed_round, access_count, decay | See §7 |
| `Belief` | id, agent_id, subject, predicate, object, confidence 0-1, evidence_memory_ids[], updated_round | Revisable |
| `Report` | run_id(s), sections[], claims[{text, citations[event_id], confidence}], verification_score | Grounding enforced |

---

## 6. Agent roster (16 agents)

Two tiers. **Tier 1 = workflow agents** (the LangGraph pipeline). **Tier 2 = persona agents**
(the inhabitants). Counts are per-run defaults and configurable 10–20.

### Tier 1 — Workflow agents (6)

| Agent | Input → Output | Technique being learned |
|---|---|---|
| **World Builder** | scenario + docs → entities, relationships, rules | Structured extraction, Pydantic-constrained output |
| **Persona Generator** | world → N agent profiles with trust matrix | Population sampling, diversity constraints |
| **Scheduler** | round state → which agents act, in what order | Deterministic policy + salience heuristics (no LLM) |
| **Referee / Environment** | actions → resolved events, metric updates | Code-first rule enforcement; LLM only for narration |
| **Analyst** | full trace → cited report | Retrieval over the run log, citation contract |
| **Critic / Verifier** | report → per-claim pass/fail | Self-check loop, groundedness eval |

### Tier 2 — Persona agents (10 default, 8–14 range)

| Archetype | Count | Goal sketch | Action set |
|---|---|---|---|
| Customer (SMB buyer) | 3 | minimise cost, avoid switching risk | `trial`, `buy`, `churn`, `post`, `reply`, `dm`, `wait` |
| Customer (Enterprise buyer) | 1 | compliance + vendor stability | + `request_rfp`, `escalate_to_legal` |
| Incumbent competitor | 2 | defend share | `price_change`, `launch_feature`, `fud_post`, `poach` |
| Investor | 1 | maximise return, manage risk | `invest`, `pass`, `publish_memo`, `pressure_founder` |
| Influencer / analyst | 1 | attention + credibility | `post`, `review`, `amplify`, `criticise` |
| Regulator | 1 | enforce rules | `inquiry`, `warning`, `fine`, `no_action` |
| Journalist | 1 | break stories | `interview`, `publish_story` |
| **Startup (the subject)** | 1 | growth under constraints | `price_change`, `launch`, `campaign`, `hire`, `respond` |

Every action is a **Pydantic model**; an agent cannot emit anything outside its own action set, and
illegal actions are rejected by the Referee with a visible `rejected_action` event (good demo material).

---

## 7. Memory layer (the centrepiece)

The whole point of the project. Four layers, one retrieval function, measurable.

### 7.1 Layers

| Layer | Store | Lifetime | Content |
|---|---|---|---|
**L0 Working** | LangGraph state (checkpointed) | one round | current feed slice, scratchpad, in-flight tool results |
**L1 Episodic** | Postgres + `pgvector` | whole run | observations, own actions, reflections — per-agent namespace |
**L2 Semantic** | Postgres + `pgvector` | cross-run (per world) | distilled facts & beliefs, agent-level summaries |
**L3 Social graph** | Postgres relational + NetworkX in-memory | whole run | who-knows-what, trust, information reach |

Namespacing is strict: `(run_id, agent_id, kind)`. **An agent can never retrieve another agent's
memories** — information must travel through events. This is what makes diffusion emergent rather
than assumed.

### 7.2 Write path

```
event → visibility filter (is this agent an audience?) 
      → compress to one-sentence observation
      → importance score 1-10 (cheap LLM call, batched per round)
      → embed (FastEmbed bge-small-en-v1.5, 384-d, local, free)
      → insert Memory row (+ source_event_ids for citations)
```
Importance is scored **once per event per audience-archetype**, not per agent, to cut LLM calls ~70%.

### 7.3 Read path — the retrieval score

Extends the Generative Agents formulation (recency · importance · relevance) with two terms we need
for a social world:

```
score(m | q, a, t) =
    w_rel · cos(embed(q), m.embedding)          # relevance
  + w_rec · exp(-λ · (t - m.round))              # recency, λ ≈ 0.25/round
  + w_imp · (m.importance / 10)                  # importance
  + w_soc · trust(a, actor_of(m)) · graph_prox   # NEW: social affinity (L3)
  - w_red · redundancy(m, selected)              # MMR-style diversity penalty
```
Defaults `w_rel .35 / w_rec .20 / w_imp .20 / w_soc .15 / w_red .10`, exposed in the UI as sliders so
the effect on behaviour is *observable*. Top-k = 8, hard cap ~900 tokens of retrieved context per turn.

### 7.4 Reflection

Every `R` rounds (default 4) or when accumulated importance since last reflection > 25, the agent:
asks 2–3 salient questions about its recent memories → retrieves → synthesises 1–3 higher-level
insights → writes them back as `kind=reflection` with `source_event_ids` preserved. Reflections are
retrievable and compound, which is where "the agent changed its mind for a reason" comes from.

### 7.5 Belief revision

Beliefs are typed triples with confidence. On contradicting evidence:
`confidence ← clamp(confidence ± α · trust(source) · evidence_strength)`, α=0.3, with the flip logged
as a `belief_changed` event. The timeline shows belief flips as markers — the single most legible
"this is really an agentic system" visual.

### 7.6 Forgetting

No deletion (we need the audit trail). Instead: `decay` multiplier on the recency term after
`access_count` stagnates, plus periodic consolidation that merges near-duplicate observations
(cosine > 0.95) into one memory with merged `source_event_ids`. Forgetting is therefore *reversible
and inspectable*.

### 7.7 Cross-run memory

A world keeps an L2 store. Run B of the same world can optionally start with "what the population
learned in run A" — a toggle, because it breaks clean A/B comparison. Having both modes teaches the
difference between *simulation reset* and *continual memory*.

### 7.8 Production techniques adopted (synthesis of the three schools)

This layer is not "vector search with extra steps". It deliberately merges what the three leading
production memory systems each do best, so the learning covers all of them:

| From | Technique we implement |
|---|---|
**Mem0** (vector + KG + facts) | Extract candidate facts per event and **reconcile against existing memory** with an explicit `ADD / UPDATE / DELETE / NOOP` decision instead of blind appending |
**Zep / Graphiti** (temporal KG) | **Bi-temporal validity** (`valid_from`, `valid_to`, `ingested_at`): a contradicted fact is *invalidated with the boundary recorded*, never deleted — this is what makes belief history auditable |
**Letta / MemGPT** (OS-inspired tiers) | A small **agent-editable core memory block** always in context (self-summary + active goals) that the agent rewrites via tool calls, over a searchable archival tier |
**Retrieval engineering** | **Hybrid search in one SQL statement**: pgvector HNSW (on `halfvec`, `m=16`, `ef_construction=100`, tuned `ef_search`) + GIN `tsvector` keyword search, fused with **RRF** (`Σ 1/(60+rank)`), then **cross-encoder reranked** top-30 → top-8 via FlashRank (~4 MB, CPU, no torch) |
**Context engineering** | The four moves — *write / select / compress / isolate*: an append-only event log living outside the context window, per-agent isolated context, round-history compaction, and pointer-style retrieval instead of raw replay |

### 7.9 Deferred experiment: rent vs build

Phase-late optional module: ingest the same run into **Graphiti** (open-source temporal KG, Apache-2.0,
on Neo4j Aura Free) and compare retrieval quality and token cost against our layer **on the same probe set** — alongside Mem0
and the LangGraph `PostgresStore`. Strong interview story, costs nothing extra, and it is **not** on
the critical path.

---

## 8. Simulation loop

Per round, as a LangGraph graph:

```
[0] snapshot      – persist world state, metrics (code)
[1] schedule      – pick 4-6 active agents by salience + fairness (code, seeded RNG)
[2] perceive      – visibility filter → each active agent's new feed slice (code)
[3] write memory  – batched importance + embed + insert (1 LLM call per round, batched)
[4] retrieve      – §7.3 per active agent (code)
[5] deliberate    – fan-out: 1 structured LLM call per active agent → Action + rationale
[6] resolve       – Referee: validate vs rules/resources → Events (code first, LLM narration only if needed)
[7] broadcast     – append events to feed, update L3 graph, update metrics (code)
[8] reflect       – conditional edge: due agents reflect (LLM)
[9] beliefs        – conditional: revise beliefs touched by this round's events (LLM, batched)
→ loop or halt (max rounds | convergence | budget exhausted)
```

**Budget:** ~8–11 LLM calls per round → **~140–180 calls and ~350–450k tokens per 15-round run**.
Checkpointed after every node, so a rate-limit stall resumes instead of restarting.

**Determinism contract (required for A/B):** pinned `(model, temperature≤0.4, seed, prompt_version_hash,
scheduler RNG seed, retrieval weights)`. Everything non-deterministic that remains (LLM sampling) is
averaged over **3 paired repeats** before a comparison is reported — the UI reports the mean and spread,
never a single run, for any claim of "B beat A".

---

## 9. Comparison & metrics

Run-level metrics computed by code (never by an LLM) each round:

| Metric | Definition |
|---|---|
`adoption` | # customer agents in `customer` state |
`trial_funnel` | trial → buy → churn counts |
`net_sentiment` | mean sentiment of public posts, weighted by author reach |
`share_of_voice` | % of public posts mentioning each company |
`regulatory_risk` | 0-1 from regulator actions + open inquiries |
`investor_confidence` | 0-1 from investor memos/decisions |
`runway_rounds` | startup cash ÷ burn |
`info_reach` | % of agents who know the key fact (from L3 graph) |

**Comparison output:** per-metric final value + trajectory, Δ with spread across repeats, and a
**divergence point** — the earliest round where the two runs' metric vectors separate beyond the
within-condition noise band, plus the events at that round. That last item is the feature that makes
the whole thing feel like analysis rather than a toy.

---

## 10. Analyst report contract

Report = JSON → rendered Markdown. Every `claim` must carry ≥1 `event_id`. Pipeline:
Analyst drafts → **programmatic check** (do the IDs exist? is the cited event's actor/round consistent
with the claim's subject?) → Critic agent judges support per claim → unsupported claims are either
dropped or demoted to "speculative" with a visible badge. We publish a **groundedness score**
(= supported claims / total claims) on every report. Sections: Executive summary · What happened
(timeline) · Why (mechanisms with citations) · Counterfactual (A vs B) · Risks & leading indicators ·
Confidence & limitations.

---

## 11. Tech stack (all free)

| Layer | Choice | Free-tier reality / why |
|---|---|---|
**Orchestration** | LangGraph 1.2.x (1.2.15, Oct 2026) | OSS. Graphs, checkpointing, interrupts, time-travel — exactly L2/L3 |
**LLM plumbing** | LangChain 1.4.x (`create_agent`, agent middleware, structured output) | OSS. `create_react_agent` is deprecated → use `create_agent`. (Blog claims of a "LangGraph 2.0" are wrong as of Oct 2026; 1.2.x is latest) |
**Primary LLM** | Google Gemini free tier (`gemini-2.5-flash`, `-flash-lite`) | Free API key, no card; ~10 RPM / 250k TPM / 500–1500 RPD per project |
**Secondary LLM** | Groq free (`openai/gpt-oss-20b`) | 30 RPM / 1000 RPD — used for the parallel persona fan-out where RPM is the bottleneck |
**Offline fallback** | Ollama (qwen3 / llama3.x local) | For prompt iteration at zero quota cost |
**Embeddings** | FastEmbed `BAAI/bge-small-en-v1.5` — local ONNX, CPU, 384-d | Gemini's free embedding quota (~100 RPD) cannot cover thousands of memories; local is unlimited and offline |
**Vector + relational** | Postgres 16 + `pgvector` (Docker local; Neon free 1 GB for hosted) | One store for rows *and* vectors = less to operate, and teaches real hybrid SQL+ANN retrieval |
**Graph** | Relationship tables + NetworkX in memory | Zero infra; all graph algorithms we need (reach, centrality, paths). (Kuzu is archived — avoided.) |
**Checkpointer** | `langgraph-checkpoint-postgres` | Same DB |
**Backend** | FastAPI + Pydantic v2 + SQLAlchemy 2.0 + Alembic + `uv` | Typed contracts end-to-end |
**Streaming** | SSE (`text/event-stream`) | Simpler than WebSockets, enough for one-way round streaming |
**Observability** | **Langfuse self-hosted** (MIT, OTel-native, free, unlimited locally) **+** LangSmith Developer (free: 1 seat, 5k traces/mo, 14-day retention) | Instrument once via OpenTelemetry: Langfuse is the unlimited local backend; LangSmith gives the LangGraph-native trace view plus dataset/eval tooling inside its 5k/mo cap |
**Frontend** | Next.js (App Router) + TS + Tailwind + **shadcn/ui blocks** | Copy-paste blocks, not a hand-built design system (§11.1) |
**Data fetching** | TanStack Query + native `EventSource` | Cache/invalidate discipline; SSE for live rounds |
**Charts** | **shadcn/ui charts** (Recharts v3 under the hood) | Pre-styled; ~50 KB gz vs ~200 KB+ for Tremor. Metrics and timeline markers need zero custom chart code |
**Relationship graph** | **React Flow (xyflow)** + `dagre` layout | Our graph is ≤40 nodes / ≤120 edges and must be *editable* in the world builder — React Flow wins for editing; Cytoscape/Sigma target 5k–100k-node exploration we don't have. Centrality is computed server-side in NetworkX |
**Event feed** | **react-virtuoso** | Chat-style virtual list with sticky groups and follow-output built in — zero custom virtualization |
**Agent chat** | **assistant-ui** (MIT, headless, on shadcn + Tailwind) | Threads, streaming, tool-call rendering out of the box |
**Tables** | shadcn data-table block (TanStack Table) | Memory / belief / event inspectors |
**Types** | `openapi-typescript` generated from FastAPI's OpenAPI | Types generated, never hand-written |
**Tests** | pytest + pytest-asyncio + Vitest + Playwright (smoke) | — |
**Hosting** | Vercel (web, free) · Render free web service for API (750 h/mo, 512 MB, sleeps after 15 min) · Neon free DB | Cold start is acceptable for a demo; local Docker is the primary dev target |

**Rate-limit engineering (explicit requirement):** a `ModelRouter` with per-provider token buckets
(RPM/TPM/RPD), priority queueing (persona turns > reflections), automatic provider failover,
exponential backoff, response caching keyed on `(prompt_hash, model, seed)`, and a per-run hard token
ceiling that halts the run gracefully with a partial report rather than failing.

---

### 11.1 Frontend policy (deliberate non-goal)

The frontend exists to make the agent and memory systems **legible and demo-able**. It is not a
learning objective, so it is built by assembly, under hard rules:

- **Budget: ≤15% of total project effort**, concentrated in one phase plus small per-feature additions.
- **No custom design system, no custom charts, no custom virtualization, no custom chat UI.** Every such
  need is met by shadcn blocks, shadcn charts, react-virtuoso, React Flow, or assistant-ui.
- **Scaffold, don't author**: start pages from shadcn dashboard blocks (or v0-generated blocks) and delete what we don't need.
- **No extra state library** — TanStack Query + URL state + one `useRunStream` SSE hook. No Redux/Zustand.
- **Types are generated** from the backend OpenAPI schema; the API contract is the single source of truth.
- "Good enough and consistent" beats pixel-perfect; dark mode and a11y come free with shadcn and we don't tune them.
- Anything needing bespoke frontend engineering (custom graph physics, animation choreography, mobile layouts) is **cut**, not built.

## 12. Architecture

### 12.0 Repository layout

```
SimuFish/                 # repo root = the backend (no extra backend/ wrapper)
  app/                    # FastAPI application package  (§12.1)
  tests/ alembic/ scripts/
  pyproject.toml  docker-compose.yml  Makefile  .env.example
  platform/               # the ENTIRE frontend lives here  (§12.2)
  docs/                   # PRD, ROADMAP, notes
```

### 12.1 Backend layout (strict layering, inner layers never import outer)

```
SimuFish/
  app/
    main.py                  # app factory, lifespan, router mounting
    api/v1/                  # HTTP only: routers, request/response schemas, deps
      scenarios.py worlds.py runs.py compare.py reports.py chat.py stream.py
    core/                    # config (pydantic-settings), logging, errors, security, rate limits
    domain/                  # PURE: entities, value objects, action schemas, metric defs. No I/O.
    services/                # use-cases: world_builder, run_orchestrator, comparison, reporting
    agents/
      graph/                 # LangGraph definitions: nodes, edges, state, checkpointer wiring
      personas/              # archetype prompt templates + action sets
      workflow/              # world_builder, persona_gen, referee, analyst, critic
      prompts/               # versioned prompt files (hash → prompt_version)
    memory/                  # THE memory layer, framework-agnostic
      store.py retrieval.py importance.py reflection.py beliefs.py consolidation.py graph.py
    llm/                     # provider adapters, ModelRouter, token buckets, cache
    infra/                   # db session, repositories, pgvector queries, migrations, event bus
    workers/                 # async run executor, SSE publisher
  tests/{unit,integration,evals}
  alembic/                 # migrations
  pyproject.toml           # uv-managed
```
Rules: `domain` and `memory` have **no FastAPI and no LangChain imports** (so they are testable and
portable) · all DB access through repositories · services return domain objects, routers map to DTOs ·
one Alembic migration per schema change.

### 12.2 Frontend layout (`platform/`)

```
platform/
  app/
    (dashboard)/page.tsx                  # scenarios list
    scenarios/[id]/page.tsx               # builder: review & edit extracted world
    worlds/[id]/page.tsx                  # world detail + launch run
    runs/[id]/page.tsx                    # live viewer (feed | graph | timeline | metrics)
    runs/[id]/report/page.tsx             # cited report
    compare/[a]/[b]/page.tsx              # A/B diff
  features/                               # colocated by feature, not by file type
    world-builder/ simulation-feed/ agent-inspector/ relationship-graph/
    timeline/ metrics/ comparison/ report/ agent-chat/
  components/ui/                          # shadcn primitives only
  lib/                                    # api client (typed from OpenAPI), sse hook, formatters
  types/                                  # generated from backend OpenAPI schema
```
Every component in `features/` is composed from the off-the-shelf libraries in §11 — shadcn blocks,
shadcn charts, React Flow, react-virtuoso, assistant-ui. No bespoke UI primitives.
Practices: Server Components for shells/data-light pages, Client Components only where interactive
(feed, graph, sliders) · one `useRunStream` hook owning the `EventSource` with reconnect/backfill ·
TanStack Query for everything else · types **generated** from the backend OpenAPI, never hand-written ·
loading/error/empty state for every async surface · virtualised feed list.

### 12.3 API surface (v1)

| Method | Path | Purpose |
|---|---|---|
POST | `/scenarios` | create scenario (text + docs) |
POST | `/scenarios/{id}/build` | run World Builder → draft world |
GET/PATCH | `/worlds/{id}` | review / edit / approve world |
POST | `/runs` | start run `{world_id, intervention, seed, rounds, repeats}` |
GET | `/runs/{id}` | status, metrics, token ledger |
GET | `/runs/{id}/stream` | **SSE**: `round_started`, `action`, `event`, `belief_changed`, `metrics`, `round_done`, `run_done`, `error` |
GET | `/runs/{id}/events` · `/agents/{aid}/memories` · `/agents/{aid}/beliefs` | inspectors |
POST | `/runs/{id}/pause` · `/resume` · `/cancel` | control (LangGraph interrupts) |
POST | `/compare` | `{run_a, run_b}` → metric diff + divergence |
POST | `/runs/{id}/report` · GET `/reports/{id}` | generate / fetch cited report |
POST | `/runs/{id}/agents/{aid}/chat` | interrogate an agent (memory-restricted) |

---

## 13. Evaluation plan

Non-deterministic systems need numbers, so each is a CI-runnable harness in `tests/evals`:

| Eval | Method | Target |
|---|---|---|
**Memory retrieval precision** | 40+ hand-labelled probes (query → gold memory IDs) over a frozen run; report P@5, Recall@10, nDCG@10 | P@5 ≥ 0.8; beats recency-only, similarity-only, and no-rerank baselines in a published ablation table |
**Memory ability suite** | Probe set modelled on **LongMemEval's five dimensions** — information extraction, multi-session reasoning, **temporal reasoning**, **knowledge updates**, **abstention** — adapted to simulation runs | ≥80% per dimension; abstention ≥90% (an agent must say "I don't know" about events it never witnessed) |
**Retrieval cost** | tokens of retrieved context per agent turn | ≤900 tokens median, tracked per release — memory is evaluated cost-aware, not accuracy-only |
**Persona adherence** | LLM judge scores actions vs profile, 1–5 | mean ≥ 4.0 |
**Report groundedness** | programmatic citation validity + Critic verdicts | ≥95% claims valid, 0 fabricated event IDs |
**Reproducibility** | same config ×3 | metric spread within declared noise band; divergence detector does not fire on A-vs-A |
**Robustness audit** | re-run under randomised turn order, paraphrased prompts, and ±20% retrieval weights | conclusions survive all three; any that don't are reported as artifacts, not findings |
**Judge calibration** | LLM-judge vs my own labels on 30 samples | Cohen's κ ≥ 0.6 before any judge score is trusted; judge drawn from a different model family than the generator |
**Cost** | token ledger | ≤500k tokens and ≤20 min wall-clock per 15-round run on free tiers |

---

## 14. Non-functional requirements

- **Resumability:** killing the API mid-run loses at most one round (checkpoint per node).
- **Latency:** first round visible < 20 s; UI never blocks on a full run.
- **Transparency:** every agent action exposes its rationale **and** the exact memory IDs retrieved.
- **Safety:** persona agents are fictional and labelled; no real-person impersonation; scenarios
  involving real companies get a synthetic-name pass; reports carry a "simulated, not predictive" banner.
- **Portability:** one `docker compose up` + `uv sync` + `pnpm dev` for a full local stack; no cloud required.

---

## 15. Risks

| Risk | Mitigation |
|---|---|
Free-tier rate limits throttle runs | ModelRouter with buckets + provider failover + batched scoring + prompt cache; Ollama for iteration |
Agents converge to bland agreement (known LLM bias) | temperature per-persona, explicit conflicting goals, scarce resources enforced in code, adversarial archetypes, diversity check in Persona Generator |
A/B differences are just LLM noise | paired seeds + 3 repeats + noise band before any comparative claim |
Memory layer becomes "just a vector search" | retrieval weights are ablatable and *measured* (§13); reflection/belief/decay are required, not optional |
Scope creep toward MiroFish scale | agent cap 20, rounds cap 20, deferred list (§4.2) frozen until v1 ships |
**Turn-taking artifacts mistaken for social dynamics** — macro outcomes in LLM social simulations are known to be sensitive to turn order, verbosity and prompt phrasing rather than stable mechanisms | the robustness audit (§13) randomises turn order and paraphrases prompts; conclusions that don't survive are labelled artifacts. Every report states the micro-to-macro validity gap |
Frontend eats the schedule | §11.1 policy: ≤15% effort, assembly only, bespoke UI work is cut |
LangSmith 5k traces/mo exhausted | sampling + local JSONL trace mirror |
Report hallucination | citation contract + programmatic verification + Critic gate |

---

## 16. Success criteria

**Product:** a 3-minute demo — scenario in, world reviewed, run streaming, A/B diff with a divergence
point, cited report, agent interrogated — all on free infra.
**Learning:** all nine objectives in §2.1 have working code *and* a short written note in `docs/notes/`
explaining the mechanism in my own words.
**Resume artifacts:** public repo with this PRD + architecture doc, a 90-second demo video, a
blog-style writeup of the retrieval function and its ablation results, and the eval table from §13.

---

## 17. Open decisions (need your call before the roadmap)

| # | Decision | Recommendation |
|---|---|---|
D1 | Frontend: Next.js App Router vs Vite SPA | **Next.js** — Vercel-idiomatic, free hosting, better resume signal |
D2 | Default scenario domain | **AI startup market entry** (your example) as the built-in template; keep the schema domain-agnostic |
D3 | Agent count default | **16** (6 workflow + 10 persona), configurable 10–20 |
D4 | Graphiti/Neo4j swap-in | **Deferred** to an optional comparison phase, not the critical path |
D5 | Cross-run memory (§7.7) | ship **off by default**, as an explicit toggle |
D6 | Hosted deploy | **Local Docker first**; deploy to Vercel+Render+Neon only once v1 works |

---

## 18. References

- MiroFish — https://github.com/666ghj/MiroFish (five-stage pipeline, GraphRAG + persona memory, report agent)
- Park et al., *Generative Agents: Interactive Simulacra of Human Behavior* — https://arxiv.org/abs/2304.03442 (memory stream; recency/importance/relevance retrieval; reflection)
- Microsoft, *TinyTroupe* — https://github.com/microsoft/tinytroupe and https://arxiv.org/abs/2507.09788 (persona simulation for market research; validated against human studies; documents over-conservatism bias)
- OASIS (CAMEL-AI) — large-scale social simulation framework used by MiroFish
- LangGraph v1 migration + memory docs — https://docs.langchain.com/oss/python/langgraph/add-memory , https://docs.langchain.com/oss/python/migrate/langgraph-v1
- Graphiti (Zep, Apache-2.0) — https://github.com/getzep/graphiti (bi-temporal KG; the "rent vs build" comparator)
- Memory systems compared (Oct 2026): Mem0 (vector+KG+facts, extract & reconcile) · Zep/Graphiti (bi-temporal invalidation, 63.8% LongMemEval) · Letta/MemGPT (core/archival/recall tiers, agent-edited) — see https://docs.mem0.ai , https://github.com/getzep/graphiti , https://github.com/letta-ai/letta
- Memory benchmarks: **LongMemEval** (Wu et al., ICLR 2025 — 500 questions, 5 ability dimensions incl. abstention) · **LoCoMo** (multi-session QA: single-hop/multi-hop/temporal/open-domain)
- Retrieval engineering: pgvector 0.8+ (HNSW, halfvec, iterative scan) https://github.com/pgvector/pgvector · hybrid search with RRF in one SQL statement · FlashRank (~4 MB CPU reranker) https://github.com/PrithivirajDamodaran/FlashRank
- Context engineering: write / select / compress / isolate — https://www.langchain.com/blog/context-engineering-for-agents ; append-only event log + compaction (Anthropic managed agents, 2026)
- LLM social simulation rigor: *Validation is the central challenge for generative social simulation* (Springer, 2025) · *Stop Drawing Scientific Claims from LLM Social Simulations Without Robustness Audits* (arXiv 2605.18890) · *From the Fluency Fallacy to the Micro-to-Macro Validity Gap* (arXiv 2507.19364)
- Agent reliability: retries with jitter, validation gates, idempotent sagas, two-tier circuit breakers, budget guardrails, graceful degradation (2026 production playbooks)
- Frontend components (assembly only): shadcn/ui + charts · React Flow (xyflow) · react-virtuoso · assistant-ui · openapi-typescript
- Observability: Langfuse (MIT, OTel-native, free self-host) vs LangSmith Developer — https://langfuse.com , https://docs.smith.langchain.com
- Versions pinned against PyPI on 2026-10-16: `langgraph 1.2.15`, `langchain 1.4.6`, `langchain-google-genai 4.4.2`, `langgraph-checkpoint-postgres 3.2.0`, `fastembed 0.9.0`, `pgvector 0.5.1`, `graphiti-core 0.31.1`, `mem0ai 2.2.1`, `ragas 0.4.3`
- Free-tier facts verified Oct 2026: Gemini API free tier · Groq free tier (30 RPM / 1k RPD) · LangSmith Developer (5k traces/mo) · Neon free (1 GB, pgvector) · Qdrant Cloud free (1 GB, if we ever outgrow pgvector) · Neo4j AuraDB Free (200k nodes / 400k rels) · Render free web service (750 h/mo, sleeps at 15 min) · FastEmbed `bge-small-en-v1.5` (384-d, local CPU, MTEB avg 62.17)
