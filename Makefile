# SimuFish — developer entrypoints. `make help` lists everything.
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV := uv
API_PORT ?= 8000
# Pulled on demand rather than vendored: Langfuse owns its deployment topology.
LANGFUSE_COMPOSE_URL ?= https://raw.githubusercontent.com/langfuse/langfuse/main/docker-compose.yml
# A separate compose project, so `make down` cannot take Langfuse with it.
OBS_COMPOSE := docker compose -p simufish-obs -f docker-compose.langfuse.yml -f docker-compose.observability.yml
WEB_PORT ?= 3000

.PHONY: help install up demo db down logs obs-up obs-down obs-logs obs-reset psql dev api web test test-unit test-int lint fmt typecheck imports check migrate revision downgrade seed bench-durability bench-embeddings bench-index profile-run deps-audit load-test reembed llm-smoke record types types-check eval eval-agent eval-retrieval eval-memory eval-memory-judge eval-memory-ci eval-memory-full ablate clean

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install: ## Install backend + frontend dependencies
	$(UV) sync --all-groups
	cd platform && npm install

up: ## Build and start database, backend and frontend; wait for health checks
	docker compose up -d --build --wait --wait-timeout 600

db: ## Start only Postgres for host development, tests and benchmarks
	docker compose up -d --wait db

down: ## Stop the local stack
	docker compose down

logs: ## Tail the full local stack
	docker compose logs -f

obs-up: ## Start self-hosted Langfuse on :3001 (6 containers; only needed for tracing)
	@test -f docker-compose.langfuse.yml || curl -fsSL $(LANGFUSE_COMPOSE_URL) -o docker-compose.langfuse.yml
	$(OBS_COMPOSE) up -d
	@echo "Langfuse: http://localhost:3001 (login dev@simufish.local / simufish-dev-password)"
	@echo "It is seeded with the keys in .env; set SIMUFISH_OTEL_ENABLED=true to start exporting."

obs-down: ## Stop Langfuse (keeps its data)
	$(OBS_COMPOSE) down

obs-logs: ## Tail Langfuse logs
	$(OBS_COMPOSE) logs -f langfuse-web langfuse-worker

obs-reset: ## Stop Langfuse and delete its data
	$(OBS_COMPOSE) down -v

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

migrate: ## Apply migrations (advisory-locked; refuses a newer database) and checkpoint tables
	$(UV) run python -m scripts.migrate

revision: ## Autogenerate a migration: make revision m="add worlds"
	$(UV) run alembic revision --autogenerate -m "$(m)"

downgrade: ## Roll back one migration
	$(UV) run alembic downgrade -1

demo: ## Start the full stack, seed demo scenarios and import demo/*.bundle.json[.gz] runs (no model calls)
	docker compose up -d --build --wait --wait-timeout 600
	docker compose exec -T backend python -m scripts.seed
	@bundles="$$(cd demo && ls *.bundle.json *.bundle.json.gz 2>/dev/null)"; \
	if [ -n "$$bundles" ]; then \
		docker compose exec -T backend python -m scripts.bundle import --skip-existing $$(for b in $$bundles; do printf 'demo/%s ' "$$b"; done); \
	else echo "No demo bundles in demo/; scenarios only."; fi
	@echo "SimuFish is up: http://localhost:$(WEB_PORT)  (API http://localhost:$(API_PORT)/docs)"

seed: ## Insert demo scenarios
	$(UV) run python -m scripts.seed

bench-durability: ## Measure the cost of each checkpoint durability mode
	$(UV) run python -m scripts.durability_bench

bench-embeddings: ## Measure embedding throughput, cache saving and halfvec drift
	$(UV) run python -m scripts.embedding_bench

load-test: ## 50k memories through the real write path: throughput, p95, leakage, replay
	$(UV) run python -m scripts.load_harness $(ARGS)

profile-run: ## Profile one full stubbed-model run: round p95, SQL per round, loop stalls, RSS, plans
	$(UV) run python -m scripts.profile_run $(ARGS)

deps-audit: ## Audit locked dependencies for known vulnerabilities (Python via pip-audit, then npm)
	$(UV) export --locked --no-dev --no-hashes --no-emit-project -q > .audit-requirements.txt
	$(UV) tool run pip-audit --strict --disable-pip --no-deps -r .audit-requirements.txt; \
		status=$$?; rm -f .audit-requirements.txt; exit $$status
	cd platform && npm audit --omit=dev

bench-index: ## Measure index build, size, recall and latency at 1k/10k/50k rows
	$(UV) run python -m scripts.index_bench

reembed: ## Re-embed memories after an embedding model change (add ARGS=--dry-run)
	$(UV) run python -m scripts.reembed $(ARGS)

llm-smoke: ## One real call per configured LLM provider (uses free-tier quota)
	$(UV) run python -m scripts.llm_smoke $(m)

record: ## Re-record eval fixtures against live providers: make record t=tests/evals
	@echo "This spends free-tier quota. Fixtures land in tests/evals/fixtures/."
	SIMUFISH_LLM_MODE=live $(UV) run pytest $(or $(t),tests/evals) -q -s

# Scratch outputs of the two targets below; both are gitignored.
OPENAPI_JSON := platform/.openapi.json
TYPES_CHECK := platform/.api.check.d.ts

types: ## Regenerate platform/types/api.d.ts from the app's OpenAPI schema (no server needed)
	$(UV) run python -m scripts.export_openapi $(OPENAPI_JSON)
	cd platform && npx --no-install openapi-typescript .openapi.json -o types/api.d.ts

types-check: ## Fail if platform/types/api.d.ts is stale against the backend schema
	@$(UV) run python -m scripts.export_openapi $(OPENAPI_JSON)
	@cd platform && npx --no-install openapi-typescript .openapi.json -o .api.check.d.ts >/dev/null 2>&1
	@diff -q platform/types/api.d.ts $(TYPES_CHECK) >/dev/null \
		|| (echo "platform/types/api.d.ts is stale: run make types" && exit 1)
	@echo "platform/types/api.d.ts matches the backend schema"

eval: ## Run every eval suite from committed recordings (zero tokens)
	SIMUFISH_LLM_MODE=replay_only $(UV) run pytest tests/evals -p no:randomly

.PHONY: eval-personas
eval-personas: ## Resume the persona study; replay only unless ARGS="--mode cache_first"
	$(UV) run python -m scripts.eval_personas $(ARGS)

ablate: ## Regenerate the retrieval ablation table (add ARGS=--write)
	$(UV) run python -m scripts.retrieval_ablation $(ARGS)

eval-retrieval: ## Retrieval probes over the golden run (needs `make up && make migrate`)
	$(UV) run pytest tests/evals/test_retrieval_baseline.py -p no:randomly

eval-agent: ## Eval the importance scorer and print its scorecard
	SIMUFISH_LLM_MODE=replay_only $(UV) run pytest tests/evals/test_importance.py -q -s

clean: ## Remove caches and build artifacts
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage platform/.next

eval-memory: ## Phase 8 memory benchmark: replay answers with real retrieval/Postgres (ARGS="--answers off" skips answers)
	$(UV) run python -m scripts.eval_memory $(ARGS)

eval-memory-judge: ## Validate the memory judge with constructed controls, then score a held-out sample
	$(UV) run python -m scripts.eval_memory_judge $(ARGS)


eval-memory-ci: ## Phase 8 regression gate: fresh retrieval + frozen judge replay; never updates baseline
	$(UV) run python -m scripts.check_memory_regression $(ARGS)

eval-memory-full: ## Manual full regression run; append measured Markdown/SVG trend history
	$(UV) run python -m scripts.check_memory_regression --history docs/results/memory-trends.json $(ARGS)

.PHONY: audit
audit: ## Robustness matrix with scripted decisions; ARGS="--mode live --plan ..." opts into providers
	$(UV) run python -m scripts.audit $(ARGS)

.PHONY: sweep
sweep: ## Four-value/two-repeat sensitivity curves; scripted controls unless ARGS opts into live
	$(UV) run python -m scripts.sweep $(ARGS)

.PHONY: eval-grounding record-grounding
eval-grounding: ## Phase 12 report/chat gate: real Postgres, replay only, no provider credentials
	$(UV) run python -m scripts.check_grounding

record-grounding: ## Resume synthetic report/chat recordings (spends Gemini/Groq quota; never refreshes review labels)
	SIMUFISH_GROUNDING_MODE=cache_first SIMUFISH_GROUNDING_OUTPUT=/tmp/simufish-grounding-review.json $(UV) run pytest tests/integration/test_grounding_evals.py -q -s
