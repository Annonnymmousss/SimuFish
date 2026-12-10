# Architecture

SimuFish is a FastAPI backend, a Next.js frontend and one Postgres database
(with pgvector). The backend is nine packages with one allowed import direction,
enforced by tests rather than by convention. This page is the map; the
per-phase notes in `docs/notes/` explain each part in depth, and
[`MEMORY.md`](MEMORY.md) covers the memory layer.

## The layers, as the code actually imports them

<!-- BEGIN GENERATED: scripts/architecture.py -->
```mermaid
flowchart TD
    api["<b>api/</b><br/>13 modules<br/>FastAPI, Pydantic, SQLAlchemy, Starlette"]
    workers["<b>workers/</b><br/>1 module<br/>stdlib only"]
    services["<b>services/</b><br/>24 modules<br/>LangGraph, Pydantic, SQLAlchemy"]
    agents["<b>agents/</b><br/>31 modules<br/>LangChain, LangGraph, OpenTelemetry, Pydantic, SQLAlchemy, psycopg"]
    memory["<b>memory/</b><br/>17 modules<br/>Pydantic, fastembed, networkx"]
    llm["<b>llm/</b><br/>13 modules<br/>LangChain, OpenTelemetry, Pydantic"]
    infra["<b>infra/</b><br/>23 modules<br/>SQLAlchemy, asyncpg, pgvector"]
    core["<b>core/</b><br/>7 modules<br/>OpenTelemetry, Pydantic, Starlette"]
    domain["<b>domain/</b><br/>32 modules<br/>Pydantic"]
    api -->|4| services
    api -->|3| agents
    api -->|3| memory
    api -->|1| llm
    api -->|2| infra
    api -->|7| core
    api -->|5| domain
    services -->|14| agents
    services -->|10| memory
    services -->|9| llm
    services -->|16| infra
    services -->|16| core
    services -->|22| domain
    agents -->|9| memory
    agents -->|17| llm
    agents -->|3| infra
    agents -->|17| core
    agents -->|16| domain
    memory -->|1| llm
    memory -->|5| core
    memory -->|11| domain
    llm -->|7| core
    llm -->|1| domain
    infra -->|13| domain
```

Each arrow is *may import*, labelled with the number of modules in the source package that import the target. Generated from the code by `python -m scripts.architecture`; do not edit by hand.
<!-- END GENERATED -->

`app/main.py` sits outside the layers: it is the composition root that builds
the database, the model router, the pipeline and the services, and hands them
to FastAPI.

## Layering rules (enforced)

Higher layers may import lower ones, never the reverse:

```text
api → workers → services → agents → memory → llm → infra → core → domain
```

| Rule | Why | Enforced by |
| --- | --- | --- |
| The layer order above | Each phase builds on the last without making the last harder to change | import-linter `layers` contract (`pyproject.toml`) |
| `domain/` imports no framework and no I/O (no FastAPI, SQLAlchemy, Alembic, LangChain, LangGraph, httpx) | The rules of a scenario, world, memory or action are Pydantic models and invariants, testable in microseconds without a database | import-linter `forbidden` contract + `tests/unit/test_layering.py` (AST scan) |
| `memory/` imports no FastAPI, LangChain or LangGraph, and no `api`/`services` | The memory layer is the part most worth reusing; it reaches storage through Protocols | import-linter `forbidden` contract + `tests/unit/test_layering.py` |
| One LLM handle: `app.state.llm`, an `LLMPipeline` | Every model call passes the same middleware (secret scrubbing, context trimming, guards, shaping); there is no bare router dependency to bypass it | Code review; `LLMDep` is the only dependency |
| Repositories never commit; services own the transaction | A multi-repository operation stays atomic | Convention, visible in `app/infra/repositories/` |

`make imports` runs import-linter and `make check` fails on any violation. The
diagram above is regenerated from the imports, and
`tests/unit/test_architecture_doc.py` fails when it is out of date.

## What each package does

| Package | Responsibility | Examples |
| --- | --- | --- |
| `api/` | HTTP: routers map DTOs to service calls; one error envelope; write-key, body-size and request-context middleware | `api/v1/runs.py`, `api/security.py`, `api/limits.py` |
| `workers/` | Reserved for background workers (currently empty; runs execute inside the API process) | |
| `services/` | Use cases and transaction boundaries: scenarios, world builds, runs, bundles, analyst reports, interrogation | `services/runs.py`, `services/bundles.py` |
| `agents/` | Everything that talks to a model with a purpose: LangGraph graphs (world build, execution, deliberation, analyst), personas, prompts, structured output, the LLM middleware | `agents/graph/execution.py`, `agents/personas.py` |
| `memory/` | The hand-built memory layer: write path, hybrid retrieval, reranking, scoring, packing, reflection, beliefs, decay | `memory/retrieval.py`, `memory/scoring.py` |
| `llm/` | Providers, the model router, rate limits, circuit breakers, budgets, the response cache and token ledger | `llm/router.py`, `llm/limits.py` |
| `infra/` | SQLAlchemy models, repositories, the run event bus | `infra/models.py`, `infra/repositories/` |
| `core/` | Settings, logging and redaction, errors, tracing | `core/config.py`, `core/redaction.py` |
| `domain/` | Pure value objects and invariants: scenario, world, actions, referee, events, memory, halting | `domain/world.py`, `domain/referee.py` |

## A run, end to end

```mermaid
sequenceDiagram
    participant UI as Web (Next.js)
    participant API as api/v1/runs
    participant RS as RunService
    participant G as LangGraph execution graph
    participant D as Deliberation (per agent)
    participant M as memory/
    participant P as LLMPipeline → router → provider
    participant DB as Postgres

    UI->>API: POST /runs (X-API-Key)
    API->>RS: launch(world, seed, rounds, setup)
    RS->>G: start thread simulation:{run_id}
    loop each round
        G->>G: prepare → gate (pause/cancel point, checkpointed)
        G->>RS: plan (scheduler picks the active agents)
        G->>D: propose
        D->>M: perceive + retrieve memories (as of this round)
        D->>P: persona turn (structured action)
        P-->>D: validated proposal, or a recorded rejection
        G->>RS: resolve (referee applies rules in code)
        G->>RS: deliver (memories written, beliefs revised)
        RS->>DB: rounds, stream, ledger (one transaction)
        RS-->>UI: SSE /runs/{id}/stream
    end
    G->>RS: finish (halting reason)
```

Every node writes a LangGraph checkpoint (`durability="sync"`), so a run can be
paused at the gate, resumed, time-travelled from any round, and survives a
restart: on shutdown, running runs pause at their next gate with reason
`shutdown` and are relaunched on boot.

## Data

One Postgres database holds everything:

- **Application tables**: scenarios, worlds (immutable versions), builds, runs,
  rounds, the run stream, referee state, memories, links, beliefs, token
  ledger, analysis reports. Schema by Alembic (`alembic/versions/`).
- **LangGraph checkpoints** (`checkpoints`, `checkpoint_blobs`,
  `checkpoint_writes`), created by LangGraph's own setup after Alembic.
- **Caches**: model responses (what `make eval` replays with zero provider
  calls) and embeddings.
- **Vectors**: `halfvec(384)` embeddings from `BAAI/bge-small-en-v1.5`, searched
  exactly; see [`MEMORY.md`](MEMORY.md) for why there is no HNSW index.

A finished run can be exported as one bundle (its rows, its world and scenario,
and its checkpoints) and imported elsewhere; see `scripts/bundle.py`.

## Models

All model calls go through `LLMPipeline`: `scrub_secrets → trim_to_context →
guard_request → record_shaping` (plus optional payload sampling), then the
`ModelRouter`, which picks a provider per task (Gemini, Groq, Ollama) with rate
limiting, circuit breakers, failover and a per-run token budget. Responses are
cached and every call is metered in the token ledger. Prompts are versioned
files under `app/agents/prompts/templates/`.

## Security

Writes need an API key, CORS is an allowlist, bodies are capped, and seed
documents are treated as untrusted input. See [`SECURITY.md`](SECURITY.md).
