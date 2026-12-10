# SimuFish docs

| Doc | What it covers | Status |
|---|---|---|
| [PRD.md](./PRD.md) | Idea, scope, agent roster, memory-layer design, architecture, stack, evals, risks | v0.1 — approved |
| [ROADMAP.md](./ROADMAP.md) | 16 learning-corner phases with subphases and checkboxes: learn → build → verify → note | v1.0 |
| [ARCHITECTURE.md](./ARCHITECTURE.md) | Layers and rules, a generated import diagram, a run end to end | current |
| [MEMORY.md](./MEMORY.md) | The memory layer in depth: schema, retrieval math, lifecycle, benchmarks | current |
| [SECURITY.md](./SECURITY.md) | Write key, CORS, body caps, prompt injection, dependency audit | current |
| `notes/` | One note per phase: the mechanism explained in my own words | fills up as phases complete |
| [results/](./results/README.md) | Committed measurements, indexed with the command behind each | current |

**What SimuFish is:** a miniature multi-agent scenario simulator with a hand-built, production-grade
persistent memory layer — build a world from a scenario, run 12–18 agents for 10–20 rounds, change one
variable, compare outcomes, and get a report where every claim cites real simulation events.
Reference: [MiroFish](https://github.com/666ghj/MiroFish), scaled down and rebuilt on a zero-cost stack.

**Repo layout:** the backend lives at the repo root (`app/`, `tests/`, `alembic/`, `pyproject.toml`);
the entire frontend lives in `platform/`. See PRD §12.0.

**Primary learning goals:** agentic orchestration (LangGraph durable execution) and a vector/temporal
memory layer good enough to defend in an interview. The frontend is explicitly **not** a learning goal
and is assembled from off-the-shelf components (PRD §11.1).
