# SimuFish

[![CI](https://github.com/Annonnymmousss/SimuFish/actions/workflows/ci.yml/badge.svg)](https://github.com/Annonnymmousss/SimuFish/actions/workflows/ci.yml)

**A miniature multi-agent world you can audit, replay and share.** Describe a
market situation in plain words. SimuFish extracts a small world from it
(companies, markets, rules and 12 to 18 agent personas), you review and approve it,
and the agents play it out round by round, each with its own memory. Change one
variable, re-run on the same seed and compare. An analyst agent writes the
report, and every claim in it cites a real event.

![SimuFish: a scenario, the extracted world graph with cited sources, and an approved world](docs/assets/demo.gif)

The persistent memory layer is **hand-built, not rented**: hybrid lexical and
vector retrieval with reranking, temporal validity, reflection and belief
revision, all on Postgres and pgvector. That is the point of the project.
Everything runs on free infrastructure. It is a deliberately small rebuild of
[MiroFish](https://github.com/666ghj/MiroFish).

## What it does

- **World building with provenance.** Entities, relationships and rules are
  extracted from your scenario and seed documents; each one cites the exact span
  it came from, and anything that cannot be found in the sources is dropped. A
  human approves the world before anything runs, and approved worlds are
  immutable versions.
- **Agents that act on evidence.** Each persona retrieves its own memories as of
  the current round, and a non-wait action must cite enough credible,
  independent sources. Rules (pricing, budgets, capacity, legality) are enforced
  in code by a referee, not by asking a model.
- **Durable runs.** Every step is a LangGraph checkpoint: pause, resume, time
  travel to any round, and survive a restart (runs pause at a checkpoint on
  shutdown and resume on boot).
- **Comparison and reports.** Paired repeats on the same seed, a config diff, and
  an analyst report whose claims are checked by an independent critic; it
  abstains rather than inventing a claim.
- **Portable runs.** A finished run exports as one bundle and imports anywhere,
  so a demo can ship finished runs with no model calls.

## Quickstart (about five minutes)

You need Docker (with Compose) and `make`. No Python, Node or API keys are
needed to look around.

```bash
git clone https://github.com/Annonnymmousss/SimuFish.git && cd SimuFish
cp .env.example .env
make demo
```

`make demo` builds and starts the stack, applies migrations, seeds two demo
scenarios and imports the finished demo run from `demo/`. Then open:

- <http://localhost:3000>: the app. Open **Scenarios**, then a world, then its run.
- <http://localhost:8000/docs>: the API.

The first boot downloads the local embedding and reranking models (cached in a
Docker volume afterwards). `make down` stops everything and keeps your data.

**To build worlds and run agents**, add free-tier keys to `.env`
(`SIMUFISH_GOOGLE_API_KEY` from <https://aistudio.google.com/apikey>,
`SIMUFISH_GROQ_API_KEY` from Groq) and run `make up`. On a shared deployment,
set `SIMUFISH_API_KEY`: writes then need that key (paste it under **Set write
key** in the app's sidebar), while reading stays open. See
[`docs/SECURITY.md`](docs/SECURITY.md).

### Developing on the host

Requires Docker, Node 20.9+ and [uv](https://docs.astral.sh/uv/).

```bash
cp platform/.env.local.example platform/.env.local
make install          # uv sync + npm install
make db               # Postgres only, on :5433
make migrate          # Alembic, then LangGraph's checkpoint tables (guarded)
make seed             # two demo scenarios
make dev              # API on :8000 and web on :3000, hot reload
make check            # what CI runs: lint, types, import contracts, tests
make help             # every target
```

Run one app runtime at a time: `docker compose stop frontend backend` before
`make dev`.

## Architecture

```mermaid
flowchart LR
    web["Next.js app<br/>platform/"] -->|REST + SSE| api["FastAPI<br/>app/api"]
    api --> services["services/<br/>runs, builds, bundles, reports"]
    services --> agents["agents/<br/>LangGraph graphs, personas, prompts"]
    agents --> memory["memory/<br/>hybrid retrieval, rerank,<br/>reflection, beliefs"]
    agents --> llm["llm/<br/>router, limits, breakers,<br/>cache, ledger"]
    llm --> providers["Gemini · Groq · Ollama"]
    services --> pg[("Postgres + pgvector<br/>app tables, checkpoints, caches")]
    memory --> pg
```

The backend is nine packages with one import direction
(`api → workers → services → agents → memory → llm → infra → core → domain`),
enforced by import-linter and an AST test: `domain/` imports no framework, and
`memory/` imports no FastAPI or LangChain. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
has the full diagram (generated from the imports), a run traced end to end, and
the rules.

## Measured, not claimed

| What | Result | Source |
| --- | --- | --- |
| Memory retrieval on held-out probes | nDCG@10 **0.968**, all labelled evidence in the top 10, median context ~225 tokens, 0 visibility violations | [`memory-report.md`](docs/results/memory-report.md) |
| Report claims supported by their cited sources | **20/20**; independent critic agrees 20/20 | [`grounding-eval.md`](docs/results/grounding-eval.md) |
| Agent interviews | 9/10 answerable questions correct; 5/5 unanswerable ones refused | [`grounding-eval.md`](docs/results/grounding-eval.md) |
| Round latency, 60-round run | p95 **307 → 187 ms** after the performance pass | [`performance-2026-12-10.md`](docs/results/performance-2026-12-10.md) |

These come with their caveats in the linked files. The answer-quality targets
in the memory report are **not** met, the grounding labels are manual source
inspections rather than independent human labels, and the robustness audit uses
scripted decisions. [`docs/results/`](docs/results/README.md) indexes all of
them.

## Documentation

| Doc | What it covers |
| --- | --- |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Layers, rules, a run end to end, data and models |
| [`docs/MEMORY.md`](docs/MEMORY.md) | The memory layer in depth: schema, retrieval math, lifecycle, benchmarks |
| [`docs/SECURITY.md`](docs/SECURITY.md) | Write key, CORS, body caps, prompt injection, dependency audit |
| [`docs/results/`](docs/results/README.md) | Every committed measurement |
| [`docs/notes/`](docs/notes) | One note per phase: the mechanism, the numbers, what went wrong first |
| [`docs/PRD.md`](docs/PRD.md) · [`docs/ROADMAP.md`](docs/ROADMAP.md) · [`docs/CHANGELOG.md`](docs/CHANGELOG.md) | Scope, the 16-phase plan, and what each subphase shipped |

## Status

Phases 0–13 are built. Phase 14 (hardening, deploy and showcase) is under way:
ops, security basics and docs are done; deployment and the public showcase are
next. The roadmap marks every unmet exit criterion with `[~]` and the command
that would verify it.

## Stack

Python 3.12 · FastAPI · SQLAlchemy 2 (async) · Postgres 16 + pgvector · Alembic ·
LangGraph · LangChain · FastEmbed (`bge-small-en-v1.5`, local CPU) · Gemini and
Groq free tiers with an Ollama fallback · Langfuse + LangSmith · Next.js 16 ·
Tailwind 4 · shadcn/ui · TanStack Query.

Reports are simulations, not predictions; every generated report says so.
