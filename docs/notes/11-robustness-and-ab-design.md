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


## 11.3 — Calibrated divergence and trace evidence

`GET /api/v1/runs/repeats/{group_id}/divergence?baseline_group_id={calibration_id}`
compares a paired target condition with a **separate A-vs-A calibration condition**.
Both must reference the same control group and have complete, clean, matched
repeats under the existing provenance and carry-manifest guards. Self-calibration,
unpaired targets, non-A-vs-A calibrations, unrelated controls and incomplete or
failed groups reject with 409. Unknown groups return 404. No model call or new
execution is needed; the report is derived from committed receipts.

The `coordinate_band_v1` detector uses each round's mean paired B−A metric vector.
For each coordinate, its inclusive noise bounds are the symmetric maximum
absolute paired delta observed in the separate calibration. Matching the boundary
is within noise. A divergence requires the **same coordinate and direction** to
exceed its bounds for two consecutive rounds. The reported onset is the first of
those two rounds, with the confirmation round recorded separately. This conservative
rule rejects isolated spikes, alternating coordinates and direction reversals.
Missing whole rounds, unequal horizons, partial samples and non-finite values
reject rather than silently shrinking the calibration. Sparse coordinates absent
from complete observed vectors are structural zeros, as in 11.2; this permits a
new action/feature coordinate in B to be detected against its observed absence in A.

Every round also reports scaled Euclidean vector distance, the coordinate box's
circumscribed noise radius, and distance outside that box. Coordinate scales are
`max(abs(control mean), noise half-width, 1)`, avoiding a raw money balance
swamping action counts. The radius is diagnostic: **distance > radius is not the
trigger**. Coordinates are correlated and these are descriptive finite-sample
bands, not statistical significance tests or population confidence intervals.

At onset and confirmation, the report attaches the actual typed resolutions and
events for **every seed on both sides**, each qualified by run ID, seed and round.
Those are inspectable context, not a causal explanation invented by a model.
Config hashes for control/target/calibration, the algorithm version and cache modes
retain lineage. Every response includes the micro-to-macro validity caveat and
warns that cache replay cannot measure fresh provider variability.

The A-vs-A regression is a held-out condition with different run IDs from the
calibration, not a comparison against its own fitted bands. Group kind never
forces detection off: a genuine same-config breach would be reported as
`baseline_instability`, not an intervention effect. The guard passing on the
controlled fixture does not establish a universal false-positive rate for live models.

### Measured detector check

`docs/results/divergence-scripted.json` records 12 actual managed runs: one control,
one calibration, one held-out A-vs-A condition and one price intervention, each
with three seeds and three rounds. The separate calibration publishes 165
metric/round bands. Held-out A-vs-A reports no divergence. Raising Product's price
from 10 to 20 in the referee-resolved round 2 produces onset **2**, confirmation
**3**, with 12 evidence records (three seeds, two conditions, two rounds).

Proposals/model responses are scripted; **no live provider call** was made. This
checks detection, rejection and grounding mechanisms. Live variability, turn-order
robustness and scientific validity remain unmeasured; the corresponding phase
exits stay open. Reproduce with:

`uv run pytest tests/integration/test_divergence.py`

Unit cases cover inclusive boundaries, onset versus confirmation, decreases,
zero noise, sparse new coordinates, scaling, spikes, reversals, alternating
coordinates, missing/duplicate rounds, partial samples and non-finite values.
Postgres tests check independent calibration, held-out A-vs-A, actual accepted
price actions/events, service reload, API serialization and rejection paths.
Temporary probe rows and checkpoints were removed after export.

Measured 11.3 gate: **1,740 passed, no skips** in 105.33 seconds (`make check`),
including 13 new tests. Strict mypy passes on the detector contract/service;
frontend lint/typecheck pass after OpenAPI regeneration. The export's onset,
confirmation, held-out A-vs-A result and evidence count are checked. The database
was stopped after verification. No commit or live provider call was made.

## 11.4 — One-factor robustness audit

A comparison can pass config validation and still depend on a nuisance choice.
The audit fixes the reviewed world, setup, intervention, seeds and initial semantic
knowledge while changing one nuisance factor. Its 18 settings are the original
configuration, salience/random scheduling, three paraphrases of persona and
formatting/repair instructions, each of five retrieval coefficients multiplied by
0.8 and 1.2 separately, a 1,024-token cap, and a 160-character content cap.
Trait-derived lower caps still apply. Both conditions receive the same setting;
changing prompt wording preserves the action contract and abstention instructions.
The controls are persisted per run and appear in config hashes and effective
persona mechanisms. Process-wide defaults and the old default prompt bytes remain
unchanged, preserving existing replay recordings.

Each setting has four separate groups: control A, independent A-vs-A calibration,
held-out A-vs-A, and declared treatment B. Three matched seeds and six rounds make
216 runs and 1,296 committed rounds for the default matrix. Later settings reuse
the first setting's frozen semantic snapshot, including when carry is currently
disabled. Newly distilled knowledge cannot silently enter later cohorts.
Intervention declarations are validated before allocating groups, then rechecked
by the repeat layer after the semantic snapshot is frozen.

The held-out baseline must remain inside its independently calibrated bands.
Failed/incomplete runs, incompatible inputs, unknown metrics or unstable controls
cannot establish an artifact. They leave the setting unqualified or reject the
input. A robust label requires baseline support and every declared seed under
all 18 clean settings. A measured counterexample to a baseline-supported claim
is an artifact even if other settings remain unmeasured. Otherwise the label is
inconclusive. This third label is necessary: infrastructure failure and missing
coverage cannot honestly establish either robustness or an artifact.

`make audit` uses **scripted decisions**, actual Postgres, graph execution,
scheduling, referee resolution, memory delivery, ledger accounting, provenance
and the comparison engine. It spends no provider quota. Its terminal price claim
holds in every setting; its claim that the first accepted price change occurs in
round 2 fails for two random-scheduler seeds, where that event first appears in
round 4. Both conditions have fresh independent calibration at every setting.
The Markdown/JSON exports contain the plan, reference config, all condition hashes,
per-seed observations and counterexample event IDs. Scripted probe data and
checkpoints are removed after successful export unless `--keep-runs` is supplied.
These labels concern the controlled mechanism. Scripted decisions cannot show
that real model conclusions survive prompt, retrieval or verbosity changes.
Separate persona tests exercise those controls on actual persona requests,
including repair prompts, retrieval coefficients and enforced output limits.

To generate the controlled report after starting/migrating Postgres:

```bash
make up
make migrate
make audit
```

For an actual reviewed scenario, save an `AuditPlan` JSON with explicit claims,
control/treatment options and exact changed JSON Pointer paths, then run:

```bash
make audit ARGS="--mode live --plan /tmp/reviewed-audit-plan.json --output /tmp/robustness-live.md"
```

This opts into live provider work (216 runs by default); review the plan, quotas
and run budgets first. Live cohorts are retained. A `.refs.json` journal is written
before executing each cohort and can be supplied with `--manifest` to resume with
the same source/runtime configuration. A process interrupted during group
registration can leave unexecuted draft groups; the journal guarantees recovery
of fully registered cohorts, not an atomic transaction over the entire matrix.
Changing the plan hash or resuming under another backend is rejected.
Use the same plan and manifest with `--mode recorded` to classify the persisted
receipts without new model calls. Recorded analysis preserves the original backend
scope, so reading scripted data through the production service never relabels it
as live evidence. The generated `.plan.json` is the exact reviewed plan used.

Live-model robustness and external population validity remain unmeasured. These
reports describe simulation mechanisms; they do not bridge the micro-to-macro gap.

Measured 11.4 gate: **1,767 passed, no skips**, 123.36 seconds (`make check`),
including 23 new unit and four new integration tests. Strict mypy on domain,
memory and the audit service and frontend lint/typecheck pass. The full controlled
matrix qualified all 18 settings and exported 216 configuration hashes. The
terminal B−A price delta was 10.00 in all 54 treatment repeats; the timing claim
had two round-4 counterexamples. Scripted rows/checkpoints were removed. No live
provider calls, commits or pushes were made. 11.5 remains the next subphase.

## 11.5 — Paired sensitivity response curves

The audit asks whether a particular conclusion survives nuisance changes. A sweep
asks how the measured outcome changes over a declared lever. `SweepPlan` supports
an initial entity price or one persona retrieval coefficient factor. Four unique,
increasing values must include the reviewed configuration's baseline; two repeats
are the default. Values must fit money precision/bounds or the existing 0.8–1.2
retrieval control range. Duplicate metrics, mismatched scheduler seeds and early
convergence are rejected before allocation.

`SensitivityService` registers the baseline first and pairs each other point with
it. All points receive the same seeds and initial semantic snapshot. Explicit
initial-memory snapshots are respected. The only permissible config differences
are the selected initial price, or the selected retrieval factor together with
its effective persona coefficient and saved policy. World, other options, prompts,
models and runtime identities must agree across paired conditions. Analysis checks
the manifest's plan hash and each member's saved config hash, seed and intended
inputs. Historical analysis uses saved runtime identities; it does not require
restarting the original runtime merely to read committed outcomes. Actual work
still obeys the existing source/runtime drift guard.

Each point exports all samples, terminal metric means, sample standard deviations,
observed ranges, and paired differences from the baseline. These are descriptive
statistics, not calibrated significance tests or confidence intervals. Baseline
self-deltas are zero by construction; they are not an independent A-vs-A band.
Both pairs must finish cleanly at the declared horizon before a point receives a
summary. Missing rounds are never zeros. A missing holding coordinate in an
observed round can be a structural zero; a misspelled metric cannot. Bad or
incomplete points retain their issues and samples without fabricated summaries.

The controlled harness uses the actual managed graph, Postgres, scoped hybrid
retrieval, composite scoring, and referee. It supplies three fixed round-0 memories
per buyer with deterministic synthetic vectors. A trusted, important BUY memory
competes with a more query-relevant, low-importance AVOID memory and a background
candidate. The buyer profiles, trust, embeddings and initial memories are fixed
across settings. The fixed decision rule buys once if the top-ranked memory says
BUY and current price is at most 12. It never branches on the weight setting.
Non-buyers wait. Actual persona generation and credibility gates are not exercised
by this fixture, so these are not full-persona or real-model response curves.

The two four-round/two-repeat sweeps measured:

| Lever | Values | Terminal seller balance | Total buyer holdings |
| --- | --- | --- | --- |
| Initial Product price | 5 / 10 / 15 / 20 | 110 / 120 / 100 / 100 | 2 / 2 / 0 / 0 |
| Relevance factor | 0.8 / 1.0 / 1.1 / 1.2 | 120 / 120 / 120 / 100 | 2 / 2 / 2 / 0 |

At relevance 1.2 the actual composite ranking selects AVOID rather than BUY.
Stored proposal reasons and evidence IDs record that selection; accepted purchase
or wait events and final holdings/balances record the downstream mechanism. Each
point has two identical controlled outcomes. The zero sample spread is expected
under this constructed fixture; it does not establish live-provider determinism.
The price response follows the deliberately imposed affordability threshold. It
is not a discovered market demand curve or a general recommendation about weights.

Reproduce the 16-run/64-round controlled export and optional SVG plot:

```bash
make up
make migrate
make sweep
uv run --with matplotlib python -m scripts.plot_sensitivity docs/results/sensitivity-2026-11-30.json
```

The optional plotting dependency uses an isolated `uv` environment and is not an
application requirement. Dashed lines join tested points without fitting a model;
whiskers show observed ranges. Incomplete points break the curve. The standalone
plot and Markdown/JSON automatically state the validity limitations.

For a reviewed scenario, supply one `SweepPlan` JSON or a list of plans:

```bash
make sweep ARGS="--mode live --plan /tmp/reviewed-sweep-plan.json --output /tmp/sensitivity-live.md"
make sweep ARGS="--mode recorded --plan /tmp/reviewed-sweep-plan.json --manifest /tmp/sensitivity-live.refs.json --output /tmp/sensitivity-recorded.md"
```

Live execution opts into provider work and retains its groups. `--manifest` also
resumes already registered groups; matching plan hashes, backend and source/runtime
configuration are required before executing more rounds. Controlled resumes also
check the fixture source hash. A journal is saved after registering all four
points and before executing them. Registration is atomic per group, not across
an entire sweep; a crash before journaling can leave unexecuted draft groups.
`--keep-runs` retains scripted cohorts and their journal for inspection. Otherwise
successful controlled runs remove only their own rows and checkpoints, deleting
children before their baseline regardless of value ordering. Recorded analysis
makes no new model calls and preserves the original backend label.

The exports are `docs/results/sensitivity-2026-11-30.md`, `.json`, `.plan.json`
and `.svg`. All Phase 11 implementation checkpoints are finished. Its index stays
partial because live-model robustness remains unmeasured; earlier phases' open
empirical exits also remain explicit. Phase 12.0 is the user's learning checkpoint.

Measured 11.5 gate: **1,788 passed, no skips** in 131.16 seconds (`make check`),
including 17 unit and four integration regressions. Strict mypy on domain/memory
and the sensitivity service and frontend lint/typecheck pass. Verification covers
both measured curves, paired deltas, complete seed/horizon coverage, saved input
and fixture hashes, event/action witnesses, historical reload without new model
calls, missing/incomplete-data rejection and preservation of unrelated experiments.
The export consistency checks pass and every artifact is below 512 KiB. The SVG
was visually checked. Cleanup checks found none of the eight probe groups, 16 run
rows, memories, ledger entries or checkpoint threads. No live provider calls,
commits or pushes were made; Postgres was stopped after verification.
