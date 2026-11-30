# Phase 11 — Robustness and A/B design

## Learning checkpoint

11.0 was marked complete at the user's request. A turn-taking artifact is an
outcome caused by who gets to act first, or how often they act, rather than the
intervention being studied. Repeat with paired seeds and alternative scheduler
policies; a conclusion that reverses with turn order needs to be labelled an
artifact. A-vs-A comes first because identical intended conditions still vary:
its observed spread supplies the noise band against which A-vs-B must be judged.
These simulations explore mechanisms; matching a simulated outcome does not
establish validity for a real population or bridge the micro-to-macro validity gap.

## 11.1 — What the configuration records

Registration saves a versioned `RunConfig` and a SHA-256 hash in the same
transaction as the managed run. The canonical UTF-8 JSON sorts object keys,
preserves array order and scalar types, normalizes signed floating zero and
rejects non-finite numbers. Run IDs and mutable control/status fields are excluded.

The payload includes the approved world ID/version and full content, executable
setup, run/scheduler seeds, scheduler/halting policy, questions and action risks,
carry-memory toggle, and each persona's actual mechanism-derived temperature,
retrieval weights and output limits. Model routes include ordered preferred and
fallback IDs, providers, and seed/temperature support. All prompt versions are
content hashes. Router/cache/retry policy, middleware order, token ceiling,
perception policy, package versions and a digest of application Python source
make changes to internal defaults visible. Production supplies the actually
available embedding/reranker models and whether retrieval degraded to recency.
Settings are never serialized; credentials, database URLs and tracing keys are
absent from the payload.

This is deliberately conservative: even an unrelated application source edit
changes the source digest and blocks resuming an unfinished run until its original
runtime is restored. There is no override that silently relabels the old run.
Historical runs upgraded from 0021 have SQL NULL provenance, remain inspectable,
and cannot be resumed or compared using invented inputs. They can be cancelled.
Corrupt payload/hash pairs are rejected. Runtime drift pauses before model work;
restoring the original policy allows resume, and cancellation remains available.

## Configuration comparison

- `GET /api/v1/runs/{id}/config` reads saved provenance.
- `GET /api/v1/runs/{id}/config/diff/{other_id}` returns sorted JSON Pointer
  differences with before/after values and explicit presence flags.
- `POST /api/v1/runs/{id}/compare/{other_id}` takes `declared_paths`. Every
  changed path must be declared exactly once. Parent paths, wildcards, undeclared
  changes and declarations of unchanged fields reject with 409. A-vs-A uses `[]`.
- `/runs` in the platform opens a run by ID; `/runs/{id}` displays the saved hash
  and config, shows differences, and validates the declared intervention. API
  types are regenerated from the current backend OpenAPI contract.

For example, changing the run seed also changes the scheduler seed. Both `/seed`
and `/scheduler/seed` must be declared. Changing only the round limit requires
`/halting/max_rounds`. This endpoint validates configuration compatibility; it does
not execute repeats, compare outcomes or assert scientific validity.

## Limits and the next checkpoint

A config hash is an input-policy identity, not a deterministic-output guarantee.
Providers can ignore sampling controls, and fallback selection depends on runtime
availability; the ledger records the model actually used. Current persona seeds
also include run scope (including run ID). 11.2 must establish paired randomness
explicitly rather than assuming equal top-level seeds make two runs paired.

Opt-in semantic imports are frozen by the existing preparation manifest, separately
from this registration-time config. Equal memory toggles alone do not prove equal
imported knowledge. Comparison outcome machinery must account for that manifest
before treating carry-enabled runs as matched initial conditions. No noise bands,
robustness claims or repeat-execution API are supplied by 11.1.

## Verification

Unit checks cover canonicalization, field-sensitive identity, exact intervention
declarations, JSON Pointer escaping, missing/null distinction and non-finite values.
Real-Postgres tests cover persistence, A-vs-A config identity across run IDs,
API diff/rejection, historical/corrupt provenance, no-call drift pauses,
restoration/resume, cancellation and actual persona/prompt capture. Existing run
control tests still exercise hard-kill recovery and ownership. Browser verification
uses two temporary, non-executing runs; probe data and servers are removed afterwards.

Measured gate: **1,711 passed, no skips** in 85.45 seconds (`make check`), including
19 new provenance tests. Strict mypy on capture/contracts/repository and frontend
lint/typecheck pass. Migration 0022 is applied locally. Browser checks showed the
saved hash and `/halting/max_rounds` changing from 2 to 3, rejected an empty
declaration, then accepted that exact path. No live model calls were made.
Temporary UI/API servers and probe rows were cleaned up; the database was stopped.
