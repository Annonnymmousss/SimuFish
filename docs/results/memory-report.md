# Memory evaluation report

Measured on 27 November 2026. Phase 8 implementation is complete; the absolute answer-quality targets are **not met**. This report preserves those gaps rather than changing metric definitions or filling missing human labels.

The full retriever finds all labelled held-out evidence in its first ten results, with nDCG@10 **0.968**, median packed context **225 estimated tokens**, and zero visibility violations. Answer quality remains weaker: wrong refusals, schema failures and strict-reference mismatches survive good retrieval. A validated synthetic judge is useful for repeatable diagnostics, but does not establish human agreement or population accuracy.

## Architecture

```mermaid
flowchart TD
  events["Authored events and scoped memory writes"] --> store["Postgres and pgvector"]
  store --> scope["Agent namespace and historical validity"]
  scope --> hybrid["Hybrid lexical/vector search and RRF shortlist"]
  hybrid --> rerank["Cross-encoder reranking"]
  rerank --> composite["Relevance, recency, importance and MMR"]
  composite --> pack["Pack cited context: 900 estimated tokens"]
  pack --> answer["Answer through LLMPipeline"]
  composite --> ranks["Ranking metrics against held-out gold"]
  frozen["Frozen exact answer requests and responses"] --> judge["Different-family judge through LLMPipeline"]
  controls["Authored valid/corrupted controls in both positions"] --> validation["Fixed automated validation gate"]
  validation --> judge
  judge --> sample["Ten frozen-answer diagnostic scores"]
  ranks --> regression["Reviewed baseline: drop over 3 points fails"]
  sample --> regression
```

Gold labels enter scoring after retrieval; they are not query inputs. The answer path is shown for context. CI measures **fresh retrieval** and separately replays the judge on **frozen answer contexts**. It does not silently assign old answers or judge scores to changed retrieval contexts.

## Dataset and measurement conditions

- Authored reference scenario: 20 rounds, 97 events, 359 scoped memories. It is not a captured production simulation.
- Fifty retrieval probes and fifty ability questions; each suite has eight dev and 42 held-out test items. Fact-family split checks prevent tuning on nearby test facts. Paired questions are correlated and the corpus is small.
- Ranking means use 32 nonempty-gold probes; ten empty-gold cases are reported separately. Recall@10, graded nDCG@10 and MRR@10 use ten ranks; P@5 counts five slots, including missing results.
- Models: `BAAI/bge-small-en-v1.5` (384-dimensional embeddings), `Xenova/ms-marco-MiniLM-L-6-v2` (reranking). Thirty candidates, ten returned ranks, 900-token context estimate. Weights were frozen from Phase 6 development, not tuned on this test split.
- Local models and unique query embeddings warm before timing; paired retrieval/ability questions share a request. p95 excludes model loading, packing and provider time. These are single-machine warm measurements, not production load guarantees.

## Ablation results: fresh Postgres and real local models

| variant | P@5 | Recall@10 | nDCG@10 | MRR@10 | median context estimate | retrieval p95 ms |
|---|---|---|---|---|---|---|
| full | 0.2625 | 1.0000 | 0.9678 | 0.9594 | 225.0 | 59.5 |
| cosine-only | 0.2375 | 0.9844 | 0.8860 | 0.8795 | 250.5 | 2.7 |
| no-rerank | 0.2563 | 1.0000 | 0.9304 | 0.9167 | 256.0 | 17.3 |

**Sparse-label ceiling:** standard P@5 cannot exceed **0.2625** on these 32 probes because most have only one or two labelled relevant memories. Full retrieval reaches that ceiling. The roadmap target P@5 ≥0.8 is impossible on this annotation scheme; it remains visibly unmet. Phase 6’s normalised precision is a different metric and is not substituted here.

Full versus cosine-only gains roughly 8.3 percentage points of nDCG and 2.5 points of standard P@5, with more latency and reranking cost. Removing the reranker retains Recall@10 but reduces ranking quality. These comparisons describe this synthetic corpus, not universal superiority.

## Answer diagnostics: two different measurements

### Full-variant strict reference checks

All 42 full-variant frozen answers replay against matching fresh contexts on this machine. Strict reference accuracy requires the reference string and gold citations, so it rejects some valid paraphrases. This table is not semantic accuracy.

| dimension | n | strict reference accuracy | evidence complete |
|---|---|---|---|
| extraction | 8 | 1.000 | 1.000 |
| multi_round | 8 | 0.000 | 1.000 |
| temporal | 8 | 0.750 | 1.000 |
| knowledge_updates | 8 | 0.750 | 1.000 |
| abstention | 10 | 0.900 | n/a |

Correct abstention is **0.900** (10 cases); wrong refusal on answerable questions is **0.15625** (32 cases). All three variants achieve 9/10 correct abstentions. Evidence completeness is a retrieval diagnostic, not an answer score.

### Separate frozen-answer semantic sample

The sample contains ten distinct held-out questions drawn across retrieval variants, **two per dimension**. It is not a per-variant comparison and is not the full 42-question ability suite. Its contexts are frozen; changed fresh contexts never borrow these scores. Controls and the original optional human-review question groups are excluded.

| dimension | sampled n | judge-rated accuracy |
|---|---|---|
| extraction | 2 | 0.500 |
| multi_round | 2 | 0.500 |
| temporal | 2 | 0.500 |
| knowledge_updates | 2 | 1.000 |
| abstention | 2 | 1.000 |

Three sampled dimensions are below 0.8. No claim that every ability exceeds 0.8 is justified. With n=2, a single decision moves a dimension by 50 points; these frozen diagnostic values are useful for regression detection, not confident population estimates.

## Judge discipline and costs

Candidate answers were generated by Gemini through Google; the judge is `openai/gpt-oss-20b` through Groq. Groq is the hosting provider; this does not call the OpenAI API. The actual model must remain in a different family from the candidate model, and failover is disabled.

On 27 November the user approved making human κ optional. The replacement uses 30 constructed controls, balanced by expected verdict and dimension, each presented in both answer positions. The 60 distinct requests cover valid references, fenced/alternative formats, equivalent wording, wrong/stale/future values, invalid citations and instruction injection.

Before the run, thresholds were fixed at 90% overall and per-class accuracy, 80% in every dimension, 90% position consistency, and zero accepted critical controls. Actual results: **60/60 correct**, **100% position consistency**, **zero critical false positives**. Expected verdicts come from authored facts and controlled corruptions, not from copying the judge’s predictions. This validates basic constructed rubric adherence; human agreement and broader semantic validity remain unmeasured.

| activity | response / billable tokens | registry price estimate USD | notes |
|---|---|---|---|
| Original 126 candidate recordings | 95,592 / 95,592 | 0.035678 | Historical hosted answer run |
| Current automated judge controls + ten-question sample | 66,510 / 66,510 | 0.008706 | Initial recording plus distinct-format refresh |
| Current full retrieval/answer replay | 95,592 / 0 | 0 | 126 exact-context cache hits on this host |
| Current automated judge replay | 66,510 / 0 | 0 | 70 cache hits; separate from answer tokens |

Token estimates for packed retrieval context are character-based; provider response usage above comes from recorded metadata. Dollar figures use the model registry’s list-price estimates, not an invoice. Local embedding/reranking CPU cost is not monetised. Historical failed/human-mode judge attempts have separate ledgers; replay rows are not new spend.

## Regression protection and reproduction

```bash
make up
make migrate
make eval-memory-ci       # fresh retrieval + frozen semantic replay; no providers
make eval-memory-full     # same checks plus append measured trend history
make eval-memory          # full fresh retrieval with portable exact answer replay
make down
```

The reviewed baseline is `tests/evals/cases/memory_regression_baseline.json`. CI fails on a drop **greater than three percentage points** in any ranking metric for any variant or any sampled ability dimension. Exactly three points is allowed. It also rejects changed contracts/coverage, missing or nonfinite metrics, invalid judge evidence, visibility violations and context-budget overflow. Missing baselines fail before measurements. CI cannot write baselines; explicit initial creation refuses an existing file.

Baseline contracts bind fixture hashes, models, weights, retrieval settings, prompts, the control oracle and every sampled answer input/request. A deliberate empty retriever is tested through real Postgres and the gate runner: full P@5/Recall@10 become zero and the gate fails without changing the baseline. A separate CLI test verifies a failed gate exits nonzero. Remote GitHub Actions itself still needs the user’s commit/push to run.

[Measured trend history](memory-trends.md) contains two actual manual runs, not fabricated historical points. CI publishes fresh evidence as an artifact and supports manual workflow dispatch. History updates are explicit; routine CI runs do not modify tracked data.

## What surprised us and what remains

1. Perfect labelled Recall@10 did not produce reliable answers. Wrong refusals and number-versus-string output errors can dominate even with complete evidence.
2. Precision’s denominator matters: the original 0.8 target exceeds this dataset’s theoretical P@5 ceiling. Replacing it silently with normalised precision would make the headline misleading.
3. Stable citation UUIDs did not guarantee cross-machine replay: numerical ranking/packing differences change exact request keys. Fresh unrecorded contexts are explicitly unscored, while all 126 frozen inputs replay independently. A dimension with incomplete answers stays unavailable.
4. Reasoning models can exhaust an output budget before producing a verdict. The failed 900-token attempt remains a replay regression; current judging uses 2,048 tokens. Judge controls are checked before sample scoring, and interrupted runs cannot leave a success report.
5. A small deterministic semantic sample is cheap and reproducible, but coarse and correlated. Synthetic control success is not a substitute for independent human adjudication when making broader quality claims.

All implementation subphases are delivered. Remaining quality work is explicit: define a feasible precision target or expand relevance annotations in a new version, improve the answerer on **dev** examples, and evaluate on a genuinely independent held-out set. Do not tune prompts or thresholds to these test answers, edit gold labels to get green metrics, or promote current sample accuracy into a population claim. Human κ remains an optional strengthening step.

## Verification

`make check` passes **1,268 tests with no skips**, including 42 new regression
checks. The new CI command also passes locally. The deliberately empty retriever
fails the real-Postgres gate test as expected. Strict evaluator type checks and
architecture contracts pass. The database was stopped after verification. A
hosted GitHub Actions result requires the user to commit/push; no git commit was
created by this work.

## Evidence

- [Fresh full evaluation, 27 November](memory-eval-2026-11-27.json) and its [tables](memory-eval-2026-11-27.md).
- [Reviewed baseline run](memory-regression-baseline/gate.md) and [second manual run](memory-regression-latest/gate.md).
- [Automated judge results](memory-judge-validation.json), [initial recording](memory-judge-validation-initial-live.json) and [final recording refresh](memory-judge-validation-live.json).
- [Dataset and evaluation instructions](../../tests/evals/README.md).
- Regression behavior: `tests/unit/test_memory_regression.py`, `tests/unit/test_memory_regression_runner.py`, and `tests/integration/test_memory_regression_gate.py`.
