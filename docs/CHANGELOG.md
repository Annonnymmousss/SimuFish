# Changelog

Entries are added as each roadmap subphase lands. Format: `phase · what landed`.

## [Unreleased]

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
