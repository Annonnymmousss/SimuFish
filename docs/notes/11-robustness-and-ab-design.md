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

## Limits identified in 11.1

A config hash is an input-policy identity, not a deterministic-output guarantee.
Providers can ignore sampling controls, and fallback selection depends on runtime
availability; the ledger records the model actually used. At 11.1, persona seeds
also included run scope (including run ID). The repeated-run path introduced in
11.2 below addresses this explicitly; legacy single-run recordings retain their
original scoped seed scheme.

Opt-in semantic imports are frozen by the existing preparation manifest, separately
from this registration-time config. Equal memory toggles alone do not prove equal
imported knowledge. Comparison outcome machinery must account for that manifest
before treating carry-enabled runs as matched initial conditions. The frozen group
snapshot and manifest checks in 11.2 address this. 11.1 itself supplied no noise
bands or repeat-execution API.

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


## 11.2 — Paired repeats and the first yardstick

`POST /api/v1/runs` now accepts `repeats` (default **3**, bounded 1–10). The
response retains the first member's ordinary run report and adds `repeat_group_id`
and all `run_ids`. Use `repeats: 1` for one run. Each member keeps its existing
inspection, SSE, cost and pause/resume/cancel endpoints. Registration of every
member and its immutable group plan is one database transaction (migration 0023).
No worker starts until it commits. After an interrupted launch, inspect the group
and resume its nonterminal member IDs through the existing run controls.

To compare conditions, create A, then create B with `paired_with` set to A's
**group ID**. Supply the same base seed and repeat count. Each repeat index gets
the same seed in both conditions; the first seed is the requested seed and later
ones are unique SHA-256-derived values. Scheduler seeds follow those values.
Persona sampling in this path hashes seed, length-framed actor ID and round,
excluding the storage UUID. The scheme is recorded in provenance. Existing
single-run/eval seed behavior is preserved to keep old recordings replayable.

B must declare every changed config path exactly, as in 11.1. An unchanged B with
`declared_paths: []` is the A-vs-A baseline. For example, changing only the round
limit requires `/halting/max_rounds`; it is an intervention, not an A-vs-A band.
A mismatched repeat count/base seed or hidden config difference rejects before
launch. Failed creation rolls back all members rather than leaving runnable orphans.

Every root group snapshots the bounded world-semantic batches for its whole roster
under one repeatable-read database snapshot, even when carry is off. Descendant
conditions inherit that same snapshot. Carry-enabled members store those exact
batches in immutable options and provenance, and preparation imports only them.
Later repeats therefore cannot consume learnings published by earlier members.
The original world/owner/source citations survive copying; no foreign-agent
knowledge is merged. This also permits a declared off-versus-on carry intervention
without resampling new world knowledge. Result validation checks the prepared
batch manifest against the frozen options.

`GET /api/v1/runs/repeats/{group_id}` exposes:

- Member seeds, statuses, stop reasons, reached rounds and quality issues.
- Each round's metric vector and count metrics as mean, sample standard deviation
  (denominator n−1), observed minimum/maximum, actual sample count and expected count.
- Paired B−A deltas by matching repeat index, not all cross-products.
- For a complete, clean A-vs-A group with at least two pairs and equal horizons,
  a symmetric descriptive band `[-max(abs(delta)), +max(abs(delta))]` per metric/round.

A missing coordinate in an observed round is zero (e.g. no buy actions). A missing
whole round is missing data, never an invented zero observation. Singleton spread
is null. Incomplete runs, failed persona turns, unequal horizons or mismatched
carry manifests prevent `comparison_ready` and suppress trusted baseline bands.
Partial series remain inspectable with their real sample counts. A nonterminal
parent condition also blocks readiness. Results retain the micro-to-macro caveat
and disclose cache execution mode; cached responses cannot estimate fresh provider
variability. These are observed finite-sample ranges, not confidence intervals or
claims of population validity. Divergence detection belongs to 11.3.

### Measured mechanism baseline

`docs/results/repeats-aa-scripted.json` records two conditions × three paired seeds
× two rounds on the actual managed graphs, Postgres round receipts and persistent
ledger. Persona proposals and model responses were scripted; **no live provider
calls** were made. The 110 metric/round noise bands are zero, as expected for this
constant-Wait mechanism check. That verifies pairing/aggregation, not the noise of
a live model or any scientific robustness conclusion. Temporary probe data and
checkpoints were removed after export. Reproduce the mechanism with:

`uv run pytest tests/integration/test_repeat_groups.py -k three_repeat_aa_baseline`

Additional checks capture actual persona requests across distinct run UUIDs,
confirm equal paired seeds and different repeat seeds, exercise atomic rollback
on a late member failure, verify the default-three API, and show later semantic
learning cannot contaminate frozen imports. The phase exits concerning divergence
and live robustness remain unticked.

Measured 11.2 gate: **1,727 passed, no skips** in 89.95 seconds (`make check`),
including 16 new tests. Strict mypy on domain/memory and the repeat service/repository
passes, as do frontend lint/typecheck after regenerating OpenAPI types. Migration
0023 is applied locally. The database was stopped after verification. No commit
or live provider call was made. Event/memory identifiers remain run-scoped for
isolation; paired seeds do not promise byte-identical prompts or responses.
