# Evaluating what an agent can actually know

**Phase:** 8 · **Date:** 2026-11-13 · **In progress: 8.0–8.2 complete**

## Learning answers

Abstention matters because fluent answers can rely on private, future or
nonexistent facts. Measure correct refusals alongside answerable-case accuracy;
otherwise always refusing appears successful. Privacy and grounding are separate. This follows the five abilities in
[LongMemEval](https://github.com/xiaowu0162/LongMemEval); the multi-hop and temporal
cases also reflect [LoCoMo](https://snap-research.github.io/locomo/).

P@5 counts relevant hits among five positions. nDCG also rewards ordering and
stronger evidence: with one direct answer (grade 2) and one contextual fact
(grade 1), moving the direct answer from first to fifth leaves P@5 at 0.4 but
reduces nDCG@5 from 1.0 to about 0.595. Recall asks how much required evidence was
found; MRR asks how soon the first relevant item appeared. See the
[Stanford IR evaluation chapter](https://nlp.stanford.edu/IR-book/html/htmledition/evaluation-of-ranked-retrieval-results-1.html)
and Ragas [context precision](https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/context_precision/)
and [recall](https://docs.ragas.io/en/stable/concepts/metrics/available_metrics/context_recall/).
Report quality with context tokens, latency and judge cost.

## Frozen substrate

8.1 freezes 20 authored reference rounds: 97 public/private/DM events, 359
observations, 50 retrieval probes and 50 ability questions (ten per dimension).
Each suite has 8 dev / 42 test items, with fact families isolated across suites.
Revisions test history; a warning → review → churn chain tests multi-round evidence.
Private, future and near-identifier facts exercise abstention.

```python
from uuid import uuid4

from tests.evals.memory_cases import load_suite

suite = load_suite()  # hashes, scopes, history, sources and labels validated
memories = suite.materialize(uuid4())  # ready for normal insertion + embedding
```

## Runner and measurements

8.2 compares hybrid → rerank → composite/MMR with cosine-only and no-rerank,
using ten returned ranks and 30 candidates. Dated JSON/Markdown report ranking,
context, latency and answers. Models/queries warm before timing; paired cases
share a measurement. Fresh run IDs isolate rows; stable prompt tags remove UUID drift. Frozen input
validation and explicit context-drift reporting handle numerical retrieval differences.

Standard P@5 is hits divided by five. Sparse labels cap it at 0.2625 here; Phase
6's normalised P@5 is a different metric. Empty-gold cases are excluded from
ranking means and measured as abstention cases. This requires revisiting the
Phase 8 P@5 exit target before claiming success, not silently redefining precision.

LLMPipeline answers use dedicated recordings, replayed by default. Strict
accuracy requires a reference match and available gold citations; errors cannot
earn abstention credit. Valid paraphrases can fail. Semantic accuracy remains
null until 8.3, whose judge must differ from the recorded Google answer family.

## Verification and limits

Fixture integrity, hand-worked metric scores, unavailable evidence, stable replay,
wrong-refusal controls and failed-run cleanup are tested. Real Postgres checks
namespace/history, run isolation and complete report generation. A real hosted run recorded 126 answers (95,592 tokens); a fresh-run replay had
126 cache hits and zero provider calls. Full nDCG@10 was 0.968, compared with
0.886 cosine-only and 0.930 no-rerank, using a median 225 estimated context tokens
and zero visibility violations. Correct abstention was 9/10; wrong refusals and
numeric schema violations remain visible. Strict multi-round matching was zero,
which is not a calibrated reasoning score. The original gate passed 1,166 tests. The CI portability fix adds independent
frozen replay and deliberately changed-context coverage: 1,181 tests now pass.
No Phase 8 exit target is claimed; judge calibration and regression thresholds
remain 8.3–8.4.

What I got wrong: stable tags did not guarantee identical retrieval contexts on
another platform. Fresh requests now keep exact cache matching and report missing
contexts as unscored; all 126 frozen inputs are checked separately. Comparing a stored memory to the entire authored domain object
flagged database-assigned ingestion timestamps as evidence changes. The evaluator
now compares authored evidence fields and tests allowed storage metadata changes.
The corpus remains synthetic, the paired suites correlated, and the labels not
independently human-adjudicated. Phase 6's original fixtures remain unchanged.
