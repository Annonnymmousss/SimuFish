# Evaluating what an agent can actually know

**Phase:** 8 · **Date:** 2026-11-13 · **In progress: 8.0–8.1 complete**

## Learning answers

Abstention is a first-class ability because a fluent answer can cite a private,
future or nonexistent fact and still sound plausible. We must measure correct
refusals alongside answer accuracy on available evidence; otherwise always
refusing appears successful. Retrieval privacy and answer grounding are separate
checks. This follows the five abilities in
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
Quality must be reported alongside context tokens, latency and judge cost: adding
unbounded context cannot count as a free improvement.

## Frozen substrate

8.1 freezes an authored 20-round reference scenario: 97 public/private/DM events,
359 scoped observations across four agents, 50 retrieval probes and 50 ability
questions (ten per dimension). Each suite has 8 development / 42 test items, with
fact families isolated across both suites. Versioned prices, confidence, budget,
region, support and deadlines test history and stale knowledge. Multi-round
questions combine evidence, including an explicit warning → review → churn chain.
Unavailable, private, future and near-identifier facts exercise abstention.

```python
from uuid import uuid4

from tests.evals.memory_cases import load_suite

suite = load_suite()  # hashes, scopes, history, sources and labels validated
memories = suite.materialize(uuid4())  # ready for normal insertion + embedding
```

## Verification and limits

23 new tests check corruption rejection and domain materialisation; a real
Postgres test inserts every observation, checks idempotency and compares scoped
historical reads for every question with expected visibility. This proves fixture
integrity/storage compatibility, not retrieval or answer quality. The full project
gate passes with 1,131 tests and no skips. 8.2 will add metrics, baselines and costs;
8.3 will calibrate judges. No Phase 8 quality score or exit threshold is claimed.

What would have been wrong: enlarging Phase 6's corpus would silently change its
published ablations. Its 36-memory fixtures remain unchanged. The new corpus is
synthetic and its paired suites share evidence, so their samples are correlated;
neither a real simulation capture nor independent human adjudication is claimed.
