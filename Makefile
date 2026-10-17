# SimuFish — developer entrypoints. `make help` lists everything.
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV := uv
API_PORT ?= 8000
WEB_PORT ?= 3000

.PHONY: help install up down logs psql dev api web test test-unit test-int lint fmt typecheck imports check migrate revision downgrade seed llm-smoke record types eval clean

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install: ## Install backend + frontend dependencies
	$(UV) sync --all-groups
	cd platform && npm install

up: ## Start Postgres (pgvector) in the background
	docker compose up -d db
	@echo "waiting for postgres..." && until docker compose exec -T db pg_isready -U simufish -d simufish >/dev/null 2>&1; do sleep 1; done && echo "db ready on localhost:5433"

down: ## Stop the local stack
	docker compose down

logs: ## Tail database logs
	docker compose logs -f db

psql: ## Open a psql shell on the dev database
	docker compose exec db psql -U simufish -d simufish

dev: ## Run API + web together (Ctrl-C stops both)
	@trap 'kill 0' EXIT; \
	$(UV) run uvicorn app.main:app --reload --port $(API_PORT) & \
	npm --prefix platform run dev -- --port $(WEB_PORT) & \
	wait

api: ## Run only the API with autoreload
	$(UV) run uvicorn app.main:app --reload --port $(API_PORT)

web: ## Run only the frontend
	npm --prefix platform run dev -- --port $(WEB_PORT)

test: ## Run the whole test suite
	$(UV) run pytest

test-unit: ## Unit tests only (no database needed)
	$(UV) run pytest tests/unit

test-int: ## Integration tests (requires `make up`)
	$(UV) run pytest tests/integration

lint: ## Ruff lint + format check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

fmt: ## Auto-fix lint and format
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

typecheck: ## mypy (strict on the inner layers)
	$(UV) run mypy app tests
	$(UV) run mypy --strict app/domain app/memory

imports: ## Enforce the layering contracts
	$(UV) run lint-imports

check: lint typecheck imports test ## Everything CI runs

migrate: ## Apply migrations to the dev database
	$(UV) run alembic upgrade head

revision: ## Autogenerate a migration: make revision m="add worlds"
	$(UV) run alembic revision --autogenerate -m "$(m)"

downgrade: ## Roll back one migration
	$(UV) run alembic downgrade -1

seed: ## Insert demo scenarios
	$(UV) run python -m scripts.seed

llm-smoke: ## One real call per configured LLM provider (uses free-tier quota)
	$(UV) run python -m scripts.llm_smoke $(m)

record: ## Re-record cached LLM responses: make record t=tests/evals
	SIMUFISH_LLM_MODE=live $(UV) run pytest $(or $(t),tests/evals) -q

types: ## Regenerate platform/types/api.d.ts from the live OpenAPI schema
	cd platform && npm run gen:types

eval: ## Run the eval suites (Phase 2+; replay mode, zero tokens)
	SIMUFISH_LLM_MODE=replay_only $(UV) run pytest tests/evals

clean: ## Remove caches and build artifacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage platform/.next
