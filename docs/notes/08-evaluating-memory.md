# Evaluating what an agent can actually know

**Phase 8 · 27 November 2026 · Implementation complete; quality targets partly unmet.**

Abstention is a first-class ability: fluent answers can invent private, future or
missing facts. Measure correct refusals separately from wrong refusal on
answerable questions; otherwise always refusing looks safe. Visibility checks
also run independently of answer correctness.

nDCG measures graded relevance with logarithmic rank discounts. MRR asks where
the first relevant result appears; Recall@10 measures evidence found. Standard
P@5 divides relevant hits by five, including missing slots. Our sparse labels
cap its attainable mean at 0.2625, so the original ≥0.8 target is impossible on
this annotation scheme. Phase 6 normalised precision is a different metric.

The authored substrate has 20 rounds, 97 events and 359 scoped memories. Each
50-question suite has eight dev and 42 held-out cases, with fact-family checks.
The full retriever combines hybrid lexical/vector retrieval, cross-encoder
reranking, composite/MMR scoring and a 900-token estimated context budget.
On 27 November it achieved Recall@10=1.0, nDCG@10=0.968, median context=225 and
p95=59.5 ms, with zero visibility violations. Cosine-only nDCG was 0.886;
no-rerank was 0.930. Timings are warm, local and not load guarantees.

Good retrieval did not guarantee good answers. Full strict-reference multi-round
accuracy is zero; paraphrases can fail that metric. Correct abstention is 9/10,
while full wrong refusal on answerable questions is 5/32. Frozen semantic
samples (two questions per dimension, drawn across variants) score extraction,
multi-round and temporal 0.5, and updates/abstention 1.0. They are diagnostics,
not population estimates, per-variant comparisons or proof of ≥0.8 ability.

The user made human κ optional on 27 November. The automated judge gate instead
checks 30 balanced constructed controls in both card positions: reference,
format/paraphrase, wrong/stale/future facts, invalid citation and injection.
Fixed overall/class/dimension/position/critical thresholds were set before the
run. All 60 distinct requests passed; position consistency was 100%. This is
rubric adherence on synthetic controls, not measured human agreement.
Candidate answers use Gemini; judging uses a different family hosted by Groq.
Recordings consumed 66,510 tokens ($0.008706 by registry prices); replay is free.

```bash
make up && make migrate
make eval-memory-ci      # fresh retrieval + separate frozen semantic replay
make eval-memory-full    # append actual Markdown/SVG trend history
make down
```

The baseline binds data, models, prompts, settings, oracle and sample coverage.
Drops greater than three percentage points fail for ranking or any sampled
ability; exactly three points is allowed. Incomplete/changed/nonfinite evidence
fails. CI cannot write a baseline; explicit initial creation refuses replacement.
An empty retriever fails the real-Postgres gate without changing the baseline.
The CLI returns a nonzero failure status. Two actual manual runs pass, and the
exact CI command passes locally. Final `make check`: 1,268 passed, no skips.

What I got wrong: stable citation IDs did not guarantee cross-machine replay.
Numerical rankings can change exact contexts. Fresh missing requests are now
unscored, while all 126 original answer requests replay independently. The
regression job never attaches frozen semantic scores to changed fresh contexts.
A failed/interrupted run cannot leave stale successful results. Reasoning-model
truncation is retained as a replay regression rather than guessed correctness.

All 8.x implementation subphases are done, but the phase stays `[~]` for the
unmet absolute quality targets. Improve answer generation on dev examples and
use a denser, independent benchmark version; do not tune held-out answers or
weaken labels to get green scores. [The report](../results/memory-report.md)
contains the architecture, tables, costs, evidence and reproduction limits.
