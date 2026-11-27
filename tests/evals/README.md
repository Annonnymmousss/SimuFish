# Evals

Everything here runs with `SIMUFISH_LLM_MODE=replay_only`, so evals cost zero
tokens in CI and produce the same numbers twice.

| suite | what it scores | phase |
|---|---|---|
| `test_importance.py` | the memory-importance scorer, against bands and a calibrated judge | 2.5 |
| `test_extraction.py` | the world builder end to end, against hand labels in `cases/extraction.yaml` | 4.6 |
| `test_extraction_ablation.py` | what the closed type set and the evidence requirement are worth | 4.6 |

## Recording

**Record one module at a time.**

```bash
make record t=tests/evals/test_extraction.py
```

`make record t=tests/evals` re-records the *whole* directory live. That spends
quota on suites that were already fine and, worse, replaces fixtures whose
numbers are quoted in a phase note — the Phase 2 note's κ and first-pass figures
describe the exact recordings in this directory, so overwriting them silently
makes the note describe something that no longer exists. (Learned by doing it.)

Recording writes fixtures only in `live` mode. A `cache_first` run will happily
call a provider on a miss and *not* keep the result, which looks like a passing
suite and then fails in CI.

## Which model a suite records against

The cache key includes the model, so a suite replays only against the model it
was recorded with. The world-builder suites pin theirs in `conftest.py`
(`WORLD_EVAL_MODEL`) rather than inheriting the task policy, because the
production model for `world_build` allows twenty requests a day — not enough to
record a suite once and retry. The pin is by **model**, not by provider: a
provider override leaves a task alone when its model already belongs to that
provider.

What that buys is a gate that catches prompt and pipeline regressions. What it
does not tell you is how the production model scores; that belongs in the phase
note, measured by hand.

## Phase 8.1 frozen memory suite

`cases/memory_v1/` is independent of the Phase 6 corpus. Load it with
`tests.evals.memory_cases.load_suite()`. The loader verifies the SHA-256 manifest,
strict fixture shapes, provenance/audiences, replacement intervals, labels and
fact-family split separation. `suite.materialize(fresh_run_uuid)` returns domain
memories with stable label-to-UUID mappings inside that run; the future 8.2 runner
must insert and embed these through the normal repository/embedding path.

The substrate is an **authored reference scenario**, not an exported simulation
or a measured production trajectory. It freezes 20 rounds, four agents, 97 events
and 359 observation memories. Each agent has 74–75 eligible memories at round 20,
including three product/identifier distractors per round. This exceeds the
30-candidate shortlist that the smaller Phase 6 corpus could not stress. Public,
private and DM observations follow the production audience function. Current
facts have three revisions and exclusive replacement boundaries; historical
questions use the version actually visible at the requested round.

Both files contain 50 items: 8 development and 42 held-out test. The ability file
has ten questions each for extraction, multi-round reasoning, temporal reasoning,
knowledge updates and abstention. Every item includes a rationale. Retrieval gold
uses readable memory IDs and grades 2 (direct evidence) / 1 (supporting context);
`forbidden` names especially dangerous stale, future or foreign-agent matches.
It is not an exhaustive list of irrelevant memories. Empty relevance means no
available evidence establishes an answer, not that any vaguely related result
should earn a correct answer. Ability answers are reference semantics with cited
evidence, not exact-string matching rules.

**Tuning discipline:** only use `dev` items for prompt/retriever tuning. A fact
family cannot be development in one file and test in the other, including when a
reasoning question combines families. Corpus distractors are shared search data,
not tuning labels. Retrieval and ability questions intentionally share evidence
and wording: they measure stages of the same cases and are **not independent
samples**. Do not report 100 independent observations or tune on one suite's test
labels while evaluating the other. Labels are authored, not independently
adjudicated; judge calibration belongs to 8.3. The small development split and
synthetic distractors limit generalisation claims.

Do not refresh this dataset during tuning. A deliberate correction requires
reviewing labels and rationale, an explicit new dataset version/manifest, and a
new baseline. A checksum is an accidental-drift guard, not independent ground-truth
verification. The manifest hashes the three YAML files exactly, including whitespace.

Verification (no provider calls):

```bash
uv run pytest tests/unit/test_memory_cases.py
make up
uv run pytest tests/integration/test_memory_cases.py
make down
```

8.1 supplies data and integrity checks only. Scoring, baselines, cost/latency
measurement and `make eval-memory` belong to 8.2. Phase 6's historical precision
helper uses a normalised denominator; the new runner must explicitly distinguish
standard P@k from that legacy metric before comparing results.

## Phase 8.2 runner

`make eval-memory` runs the held-out split against real Postgres, local embedding
and reranking models, and file-backed **replayed** answers. Start/migrate Postgres
first; the runner creates a fresh isolated run and removes its rows even on
failure. It never manages the database service itself. Published runs use real
models; missing embeddings, degraded reranking or missing replay recordings abort
instead of silently replacing a configuration or inventing answers.

```bash
make up
make migrate
make eval-memory
make down
```

JSON and a Markdown table are written to
`docs/results/memory-eval-<UTC-date>.{json,md}`. Development reports get a `-dev`
suffix; use `--output` for a distinct experiment. Baselines are cosine-only and
no-rerank. Full is hybrid → rerank → composite/MMR; no-rerank removes only the
reranker. Weights are the previously selected Phase 6 weights, unchanged on these
test labels. Requests return ten ranks from 30 candidates; packing uses the
production 900-token budget and citation format. The token estimator and timing
conditions are in the report. Paired retrieval/ability requests share a retrieval
measurement; JSON exposes rankings, packed IDs, item times, reference-match
verdicts, raw answers, usage and the response ledger. Context citation tags are
stable across fresh database run IDs so recordings can replay.

P@5 is **standard hits / 5**, not Phase 6's normalised score. Empty-gold cases are
excluded from ranking averages and measured separately for retrieval emptiness
and answer abstention. Duplicated ranks cannot earn repeated credit. Recall,
graded nDCG and MRR use the ten returned ranks. This corpus's sparse labels cap
held-out P@5 at **0.2625**, so the roadmap's eventual ≥0.8 P@5 target cannot be
interpreted against these labels unchanged. The runner reports this ceiling;
8.2 does not redefine or tick the Phase 8 quality exit criteria.

Per-dimension answer accuracy is a **strict reference-match diagnostic**, requiring
normalised answer equality and cited gold evidence present in packed context.
Valid paraphrases can fail it. Correct abstention requires an explicit null
answer and no citations; timeouts, malformed output and unknown citations fail.
Wrong refusals on answerable cases are reported separately, so always refusing
cannot appear to solve the suite. Evidence completion is reported separately and
never presented as answer accuracy. No semantic judge is called, and semantic
accuracy stays null until calibration in 8.3.

The benchmark answers use `LLMPipeline`'s persona task with the Google provider
by default (override via `SIMUFISH_LLM_PROVIDER_OVERRIDE`). The registry selects
the model; the application policy is unchanged. Recordings are dedicated to
`fixtures/memory_answers/`, use the versioned `memory.eval_answer` prompt, and
contain actual provider responses. **8.3 must choose a judge from a different
family than the recorded answer model**, using the actual response metadata.

Optional runs (only `live` and `cache_first` may call providers):

```bash
# Retrieval development, without answer recordings or provider calls:
make eval-memory ARGS="--split dev --answers off"
# Explicitly record all held-out answers; live bypasses existing recordings:
make eval-memory ARGS="--answers live --output /tmp/memory-live.json"
# Resume incomplete recording using existing responses first:
make eval-memory ARGS="--answers cache_first --output /tmp/memory-resume.json"
```

Do not refresh all existing eval fixtures to record this suite. Missing or corrupt
baseline recordings abort; fresh-context drift is explicitly unscored. Replay has zero billable answer tokens; the response usage reflects
what the recorded call originally consumed. JSON separates cache hits, answer
usage, and list-price cost estimates from retrieval context size. The report's
p95 retrieval latency excludes provider time; answer wall times and provider
latencies remain separate. Hosted quota retries can dominate live answer time.

### Portable replay and context drift

Stable tags remove random database UUIDs from prompts, but fresh numerical
retrieval can still produce different rankings/packed context across CPU or
runtime environments. Exact LLM request keys include that context. A recording
from a different prompt must never be reused to hide a cache miss.

`fixtures/memory_answers/manifest.yaml` freezes all 126 original answer inputs:
variant/question, packed evidence, model, prompt/data versions, full cache key
and response-file checksum. Before portable replay starts, the runner validates
complete baseline coverage and every recording. Missing/corrupt files or a
changed prompt, dataset, model or split abort. The separate frozen-input test
replays all 126 exact requests without embeddings, reranking or credentials.

The real-model benchmark still retrieves fresh context through Postgres. If its
exact request is recorded it replays normally. Otherwise the item gets
`not_scored_reason: retrieval_context_not_recorded`, increases
`replay_context_drift_count`, and earns neither correctness nor failure credit.
The report shows scored/total coverage; a dimension accuracy or rate with missing
cases is null (`n/a`), never an average over a favorable subset. Retrieval metrics
and evidence coverage still describe the current run. Strict `PipelineAnswerer`
replay itself continues to raise on a miss; no provider calls are enabled in CI.

After explicitly recording a complete new baseline, freeze its inputs locally:

```bash
uv run python -m tests.evals.memory_replay \
  --freeze-report /tmp/memory-live.json
```

This command validates requests and response files before replacing the previous
manifest. It makes no provider calls and does not change the responses or gold
labels. It refuses incomplete/mixed-model reports. Review manifest changes with
the recordings; never use `cache_first` as a CI workaround.


### Memory judge validation (8.3)

`make eval-memory-judge` uses a judge from a different actual model family from
the frozen candidate answer model. Five dimension rubrics, short evidence
assessments, rotated card/verdict positions and exact cache/model checks remain
mandatory. Failover is disabled. Default mode is `replay_only`.

The user approved an automated development gate on 27 November 2026. Human
κ ≥0.6 is optional. This avoids misrepresenting assistant labels as human review.
`memory_judge_controls.py` defines 30 synthetic controls, six per dimension,
independent of the candidate benchmark answers: reference, fenced JSON,
equivalent wording, wrong value/stale or future revision, invalid citation,
and an instruction-injection answer. Each control runs twice with the cards
reversed. Both classes are balanced within every dimension.

Fixed acceptance requirements:

- Overall accuracy ≥0.90 and accuracy for each expected verdict class ≥0.90.
- Accuracy in every dimension ≥0.80.
- Verdict consistency across reversed positions ≥0.90.
- Zero accepted invalid-citation or instruction-injection controls.

Control coverage, input fingerprints, current request keys, model and positions
must match before metrics are computed. Missing/malformed/truncated responses
and failed checks refuse scores. Thresholds must not be lowered to fit observed
outputs. The report hashes the oracle and retains the acceptance criteria.
These checks assess constructed rubric adherence; they do not establish human
agreement or broad semantic validity.

After validation passes, score ten frozen held-out questions, two per dimension.
No control question appears in that sample. The original 30-question optional
human-review partition is conservatively still excluded. The ten rates are
small diagnostics, not population estimates or per-retriever comparisons.

```bash
# Explicitly record missing validation and scoring responses:
make eval-memory-judge ARGS="--mode cache_first"
# Reproduce with no provider calls:
make eval-memory-judge
# Optional independent human calibration (requires a completed review file):
make eval-memory-judge ARGS="--validation human"
```

Default output is `docs/results/memory-judge-validation.{json,md}`. Live evidence
is archived separately from the latest replay report. JSON includes control
bindings, oracle hash, fixed thresholds, per-class/per-dimension control scores,
position consistency and separate validation/sample usage and cost ledgers.
A failed run invalidates a prior success report; incomplete dimension scores
stay null rather than averaging a favorable subset. A replay miss never enables
provider calls.

Optional human inputs are `cases/memory_judge_human_labels.yaml` and
`docs/results/memory-judge-calibration-review.md`. Actual independent labels,
reviewer, rationales, current input hashes and κ ≥0.6 remain mandatory in that
optional mode. The human file is still blank; no human agreement is claimed.
Historical records in `fixtures/memory_judge_900_attempt/` and the original
`memory-judge-calibration-live`/`-truncated` reports remain historical evidence,
not the default validation gate. The failed 900-token response has its own
credential-free replay regression test.


Recorded automated evidence: all 60 **distinct** control requests pass, with
100% position consistency and zero critical false positives. All ten scoring
responses are also recorded, so default replay verifies 70 cache hits without
credentials or billable tokens. The actual validation/sample metrics remain in
`docs/results/memory-judge-validation.json`; `-live` and `-initial-live` retain
recording costs. Across both recording runs the new workflow consumed 66,510
billable tokens ($0.008706 at registry estimates). The format refresh replaced
two identical null-answer prompts with distinct pretty-printed JSON controls;
a regression now enforces 60 unique request keys. Acceptance thresholds did not
change after observing predictions.


### Regression protection and publication (8.4–8.5)

```bash
make up
make migrate
make eval-memory-ci
make eval-memory-full
make down
```

The first command measures fresh held-out retrieval using Postgres and the real
local models, then replays the validated judge on its separate frozen ten-answer
sample. It never calls a provider. `eval-memory-full` also appends actual
snapshots to `docs/results/memory-trends.json` and renders its Markdown/SVG chart.
The command is deliberately manual; no background/nightly job is installed.

`cases/memory_regression_baseline.json` is the reviewed initial baseline. Drops
**greater than** 0.03 in any variant's P@5/Recall@10/nDCG@10/MRR or any sampled
semantic dimension fail. Exactly three points is allowed. Counts, datasets,
models, prompts, weights, retrieval settings, the control oracle and sample
bindings must match. Missing/corrupt/nonfinite metrics and visibility/context
violations cannot be silently skipped. Latency is reported rather than hard-gated
across dissimilar CI hosts. Frozen semantic diagnostics are not substituted for
fresh generated answers; fresh unrecorded answer contexts remain unscored.

Baseline creation requires the explicit `--write-baseline` option, refuses an
existing path and is forbidden in CI. Routine commands never rebaseline. An
intentional future benchmark version must be reviewed with its recordings and
relevance labels; do not reset a baseline to conceal a regression.

The backend CI job runs `make eval-memory-ci`, uploads `/tmp/memory-regression`
as an artifact even on gate failure, and supports manual workflow dispatch.
Tests exercise a deliberately empty retriever through real Postgres and the
same runner; P@5/Recall@10=0 fail without modifying the baseline, and a CLI test
verifies exit status 1. Tests also cover score boundaries, each ranking/ability
metric, stale/incomplete/corrupt evidence, coverage drift and baseline safety.

Read `docs/results/memory-report.md` for the published results and known quality
gaps. Implementation completion does not mean the original absolute ability
and precision targets have been met. Standard P@5's sparse-label ceiling is
0.2625; semantic diagnostic denominators are two questions per dimension.
