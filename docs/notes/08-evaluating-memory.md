# Evaluating what an agent can actually know

**Phase:** 8 · **Date:** 2026-11-13 · **In progress: 8.0–8.3 complete; 8.4 next**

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


### 8.3: an automated development gate, with human agreement optional

The user clarified on 27 November that the human κ target was advisory and
approved replacing it. The default gate now tests authored synthetic controls,
not assistant-labelled candidate answers presented as human calibration.
Thirty controls cover five dimensions with balanced valid/corrupted answers;
each runs in both card positions. Fixed thresholds test overall and per-class
accuracy, each dimension, position consistency and critical false positives.
The oracle and thresholds are recorded alongside exact request bindings.

This verifies basic rubric adherence, not agreement with people or broad
semantic validity. Human κ remains available explicitly with `--validation
human`; it stays unmeasured without independent human review. Only after the
automated gate passes do ten separate held-out questions receive judge-rated
scores. Their sample size is two per dimension, so they cannot establish the
phase's population accuracy targets. The judge must differ from the actual
candidate answer family; validation cannot transfer across models or prompts.

The early live run stopped on a 900-token reasoning truncation; the 2,048-token
human-mode retry recorded 30 answers but refused scores on pending review.
Historical reports remain distinct from current automated validation and
scoring evidence. The earlier human-label dependency has been removed from the
default workflow without manufacturing human labels or human κ.


The final live validation matched all 60 distinct requests, both verdict classes
and all dimensions; position consistency was 100%, with zero critical false
positives. Recording controls plus the ten-question scoring sample used 66,510
billable tokens ($0.008706 by registry estimates) across initial recording and a
distinct-format refresh. The latest offline run has 70 cache hits and no provider
calls/cost. Scores on the n=2-per-dimension sample are extraction 0.5, multi-round
0.5, temporal 0.5, updates 1.0 and abstention 1.0. They are deliberately reported
without claiming population accuracy. Human κ is not measured or fabricated.

Final 8.3 verification: `make check` passed 1,226 tests with no skips. The 45
judge tests include credential-free replay, broken/biased judges and incomplete
scoring runs. The database was stopped after verification.
