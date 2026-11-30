# SimuFish — working notes for Claude

A miniature multi-agent scenario simulator with a hand-built, production-grade
memory layer. See `docs/PRD.md` for what it is and why.

## Orient yourself first (in this order)

1. **`docs/ROADMAP.md`** — 16 phases, every task a checkbox. The phase index table
   near the top shows what is done. **This is the source of truth for "where are we".**
2. **`docs/CHANGELOG.md`** — what each completed subphase actually shipped, including
   the findings that changed the design. Read the entries for the last two subphases.
3. **`docs/notes/`** — one note per completed phase: the mechanism in plain words,
   the numbers measured, and what was got wrong first.

Then say what you think the next task is before doing it.

## How we work

- **Phases, in order.** Each has a `N.0 Learn` subphase the *user* does themselves —
  they will say "mark N.0 complete". You implement `N.1` onward, one subphase per
  request unless told otherwise.
- **A subphase is done when**: `make check` is green, `docs/CHANGELOG.md` has an
  entry, the `docs/ROADMAP.md` boxes are ticked, and (at a phase boundary) the phase
  note is written.
- **Do not commit.** The user commits. When asked, give a commit message — body in
  prose explaining *why*, no bullet-point-only summaries of the diff.
- **Stop what you start.** Shut down the database, API and web servers when a task ends.
- **Verify against reality.** Live providers and real Postgres have found real bugs in
  this project repeatedly. Prefer one live check over three assumptions.
- **Report honestly.** If an exit criterion is unverified (e.g. no Ollama installed),
  mark it `[~]` in the roadmap with the command that would verify it.

## Commands

`uv` lives in `~/.local/bin` and is **not** on the default PATH:
`export PATH="$HOME/.local/bin:$PATH"` first.

```bash
make check             # lint + mypy + import contracts + tests. The gate.
make up / down         # Full Docker stack: web :3000, API :8000, Postgres :5433
make db                # Database only for host development/tests
make migrate           # Alembic, then LangGraph's own checkpoint tables
make test-unit         # no database needed
make eval              # replay committed fixtures; zero provider calls
make record t=...      # re-record eval fixtures against live providers (spends quota)
make llm-smoke         # one real call per configured provider
make bench-durability  # checkpoint durability costs
make obs-up / obs-down # self-hosted Langfuse on :3001 (own compose project)
```

## Architecture rules (enforced, not aspirational)

Layering: `api/workers → services → agents → memory → llm → infra → core → domain`.
`make imports` (import-linter) and `tests/unit/test_layering.py` fail the build on a
violation. Two rules carry the weight:

- **`app/domain/` imports nothing** — no FastAPI, no SQLAlchemy, no LangChain. Value
  objects both other layers need (ledger entries, tool results) live here.
- **`app/memory/` stays framework-agnostic** — it is the part most worth reusing.

The application publishes **one** LLM handle: `app.state.llm` (`LLMDep`), an
`LLMPipeline` (middleware → router). There is deliberately no bare `ModelRouter`
dependency; reach `pipeline.router` only for the ledger, budget and breakers.

## Gotchas that have already cost time

- **Ruff formats Python inside Markdown.** Run `make check` *after* writing docs, not
  before. `skills/` is excluded because it is vendored.
- **A LangGraph node's first parameter must be named `state`.** Anything else runs
  fine and fails mypy with an unreadable overload dump.
- **Graph state holds plain dicts, not Pydantic models** — LangGraph will refuse
  unregistered types from checkpoints, and a serializer allowlist would have to be
  threaded through every checkpointer and cache.
- **Gates placed before the cache change what the cache can serve.** Credentials are
  checked *after* the cache lookup, or a recording made under a fallback model becomes
  unreplayable in CI (which has no keys).
- **Prompts are files** under `app/agents/prompts/templates/`, versioned by content
  hash, and agent prompts must declare six sections including *When you do not know*.
  `PromptRegistry.validate_all()` enforces it.
- **Show models an example shape, never a JSON Schema.** A schema dump invited
  schema-shaped replies and leaked a class docstring into the prompt; fixing it took
  structured-output first-pass rate from 0.73 to 1.00.
- **Reasoning models spend the output budget on thinking first.** Set generous
  `max_output_tokens` (600+) or you get empty completions.
- **Free-tier reality**: Groq TPM is 8,000 (its own headers say so). Gemini 2.5 is
  retired for new keys; 3.x models are served on the `v1` path. `gemini-3.8-flash` has
  roughly 20 requests/day.
- **Ollama is not installed on this machine**, so any "runs locally with no code
  change" criterion is mechanism-tested only.

## When an eval or test fails

Ask first whether the *assertion* encodes something you actually believe. In this
project, failing evals have been wrong assertions about as often as wrong behaviour —
keyword lists that didn't cover real answers, over-precise score bands, and a
self-reported confidence field that turned out to be a weak signal.
