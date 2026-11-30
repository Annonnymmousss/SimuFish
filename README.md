# SimuFish

[![CI](https://github.com/Annonnymmousss/SimuFish/actions/workflows/ci.yml/badge.svg)](https://github.com/Annonnymmousss/SimuFish/actions/workflows/ci.yml)

**A miniature multi-agent world you can run twice.** Describe a scenario in plain language;
SimuFish builds a small world from it (entities, relationships, rules, 12–18 agent personas),
runs the agents for 10–20 rounds on a shared event feed, then lets you change one variable,
re-run on the same seed, and diff the outcomes. An Analyst agent writes the final report where
**every claim cites a real event id**.

It is a deliberately small rebuild of [MiroFish](https://github.com/666ghj/MiroFish) with one
inversion: the persistent memory layer is **built here, not rented** — that is the point of the
project. Everything runs on free infrastructure.

- 📄 [Product requirements](docs/PRD.md) — scope, agent roster, memory design, architecture
- 🗺️ [Roadmap](docs/ROADMAP.md) — 16 learn-then-build phases with checkboxes
- 📝 [Notes](docs/notes) — one write-up per phase · 📊 [Results](docs/results) — ablations and benchmarks

## Status

**Phase 7 complete** — memory storage, retrieval and lifecycle mechanisms are implemented,
with durable orchestration and world building underneath. Next is Phase 8: memory evaluation
and benchmarks. The full simulation runtime, personas and run screens remain ahead;
see the roadmap for measured shortfalls and downstream integration tasks.

## Quickstart

Docker can run the complete app without a local Python or Node installation:

```bash
cp .env.example .env   # add Gemini/Groq credentials for model-backed features
docker compose up --build -d
# or: make up
```

Open <http://localhost:3000>; API docs are at <http://localhost:8000/docs>.
Compose waits for Postgres, applies Alembic and LangGraph checkpoint migrations,
then starts the API and frontend. Existing database data is retained. The first
API boot may download the local embedding/reranking models; their cache is kept
in a separate named volume. `docker compose logs -f` shows startup progress.

Provider keys are read from `.env` by the backend only. The frontend's public API
URL defaults to `http://localhost:8000` because requests run in your browser;
`backend:8000` is an internal Docker address. To use another browser-visible API
host, set `NEXT_PUBLIC_API_BASE_URL` in the root `.env`, configure
`SIMUFISH_CORS_ORIGINS`, and rebuild the frontend. The health check permits the UI
to start without provider keys; `/readyz` and the UI show missing configuration.
`make down` stops the stack without deleting database/model volumes.

For hot-reload development on the host (Docker, Node 20.9+, and uv required):

```bash
cp platform/.env.local.example platform/.env.local
make install          # uv sync + npm install
make db               # database only, on :5433
make migrate
make seed             # optional: two demo scenarios
make dev              # host API on :8000 and web on :3000
```

Use one app runtime at a time: `docker compose stop frontend backend` before
switching to `make dev`. Container-only users can seed the same examples with
`docker compose exec backend python -m scripts.seed`.

```bash
make check            # everything CI runs: lint, types, import contracts, tests
make help             # all targets
```

## Layout

```
app/           FastAPI backend (api → services → agents → memory → llm → infra → core → domain)
platform/      the entire frontend (Next.js App Router, assembled from shadcn/ui blocks)
alembic/       migrations          scripts/   seed and ops scripts
tests/         unit · integration · evals     docs/      PRD, roadmap, notes, results
```

The layering direction is enforced, not aspirational: `make imports` (import-linter contracts) and
`tests/unit/test_layering.py` both fail the build if `app/domain` or `app/memory` reach for a
framework or an outer layer.

## Stack

Python 3.12 · FastAPI · SQLAlchemy 2 (async) · Postgres 16 + pgvector · Alembic · LangGraph 1.2 ·
LangChain 1.4 · FastEmbed (`bge-small-en-v1.5`, local CPU) · Gemini and Groq free tiers with a local
Ollama fallback · Langfuse + LangSmith · Next.js 16 · Tailwind 4 · shadcn/ui · TanStack Query.

Reports are simulations, not predictions — see the limitations section of any generated report.
