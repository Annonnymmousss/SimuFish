# Architecture & layering
**Phase:** 0 · **Date:** 2026-10-16

## What problem does this solve?
An agent system accumulates moving parts fast: prompts, graphs, vector queries, a referee, a
streaming API. If business rules live wherever it was convenient, every later phase makes the
previous one harder to change. Phase 0 fixes the shape of the project *before* there is anything
interesting in it, so the interesting parts have somewhere to go.

## How it works
Eight packages with one allowed import direction:

```
api · workers  →  services  →  agents  →  memory  →  llm  →  infra  →  core  →  domain
```

Each arrow means "may import". Nothing points backwards. Two rules carry most of the value:

- **`domain/` imports nothing** — not FastAPI, not SQLAlchemy, not even `app.core`. It is Pydantic
  models and invariants, so the rules of a Scenario (and later a World, Memory, Belief) can be tested
  in microseconds with no database.
- **`memory/` must stay framework-agnostic** — no FastAPI, no LangChain/LangGraph. The memory layer
  is the part of this project I most want to reuse elsewhere, and the way to keep it reusable is to
  forbid the imports that would tie it down.

Everything else follows from those: repositories are the only code that touches a SQLAlchemy session
and they accept/return domain objects, so services never see ORM rows; services own the transaction
boundary (repositories never commit), so a multi-repository operation can stay atomic; routers only
map DTOs to service calls.

The project's `skills/fastapi.md` suggests a flatter `models/ schemas/ routers/` layout. I kept its
patterns (lifespan, pydantic-settings, async engine with `pool_pre_ping`, service layer, DI,
exception handlers, pagination) but used the PRD's stricter layering, because "group by layer with an
enforced direction" survives 16 phases better than "group by file type".

## The code that matters
Enforcement, not aspiration — this is the whole point of Phase 0:

```python
# tests/unit/test_layering.py  (AST scan: fast, no deps)
FORBIDDEN = {"domain": {"fastapi", "sqlalchemy", "langchain", "app.infra", ...}}


def violations(package_dir: Path, forbidden: set[str]) -> list[tuple[str, str]]:
    return [
        (f.name, m)
        for f in package_dir.rglob("*.py")
        for m in imported_modules(f)
        for bad in forbidden
        if m == bad or m.startswith(f"{bad}.")
    ]
```

Plus three import-linter contracts in `pyproject.toml` (one `layers`, two `forbidden`). Verified by
adding `from sqlalchemy import select` to `app/domain/scenario.py`: the unit test failed with
`assert not [('scenario.py', 'sqlalchemy')]` and import-linter reported `Contracts: 2 kept, 1 broken`.
Reverted; both green again.

## Numbers
- 32 tests (21 unit, 11 integration) in ~1.1 s; unit tests need no database.
- `mypy app tests` clean; `mypy --strict app/domain app/memory` clean.
- Migrations verified up → down → up (same check runs in CI).
- `/readyz` reports three components: `database: ok`, `model_registry: ok (4 models declared)`,
  `embeddings: disabled (enabled in phase 5)`.

## What I got wrong first
Two bugs the tests caught, both worth remembering:

1. **`/healthz` read the wrong settings.** The handler depended on `get_settings()`, which is a
   `@lru_cache`'d *process-wide* instance — so an app created with explicit settings (every
   integration test, and any future multi-app setup) reported the wrong environment. Fixed with
   `get_app_settings(request)`, which reads `request.app.state.settings` and only falls back to the
   global cache. Lesson: if the lifespan sets it, dependencies should read it from `app.state`.
2. **The error envelope could not serialize its own details.** Pydantic's `ValidationError.errors()`
   includes a `ctx` holding the original `ValueError` object, so a domain-rule violation produced a
   500 (`TypeError: Object of type ValueError is not JSON serializable`) instead of a 422. Fixed at
   both ends: `include_context=False` at the source, and a `_jsonable()` coercion in the handler so
   *no* call site can ever break the envelope.

Also: `async def list(...) -> list[Scenario]` inside a class is a trap — the method name shadows the
builtin in class scope and mypy reports "Function ... is not valid as a type". Renamed to `list_page`.

## What I'd do differently at 10× scale
- Split `infra` per store (`infra/sql`, `infra/vector`, `infra/graph`) once Phase 5 lands, keeping one
  repository per aggregate rather than per table.
- Move the run executor out of `workers/` into a real queue (arq on Upstash free Redis) the moment two
  runs need to execute concurrently on a deployed box; in-process asyncio is fine for a laptop demo.
- Make settings a hierarchy (`Settings.llm`, `Settings.memory`, `Settings.obs`) — the flat namespace
  is already 25 keys and Phase 1 adds more.
