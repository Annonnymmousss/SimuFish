# Memory evaluation — 2026-11-27T11:27:42.546357+00:00

Dataset `memory-v1`, split **test**; answers **replay_only**.

P@5 uses five slots, including missing slots; ranking means exclude empty-gold cases. MRR is measured over the ten returned ranks. Sparse labels cap attainable P@5; the ceiling is reported alongside it. Phase 6 normalised P@5 is not comparable.

| variant | ranking n | P@5 | P@5 ceiling | Recall@10 | nDCG@10 | MRR@10 | context tokens median (est.) | retrieval p95 ms | violations |
|---|---|---|---|---|---|---|---|---|---|
| full | 32 | 0.263 | 0.263 | 1.000 | 0.968 | 0.959 | 225 | 59.5 | 0 |
| cosine-only | 32 | 0.238 | 0.263 | 0.984 | 0.886 | 0.880 | 250 | 2.7 | 0 |
| no-rerank | 32 | 0.256 | 0.263 | 1.000 | 0.930 | 0.917 | 256 | 17.3 | 0 |

## Ability diagnostics

Exact accuracy requires an actual answer run, a strict reference match and cited gold evidence in packed context. It can reject valid paraphrases. It is **not a calibrated semantic accuracy**. The separate eval-memory-judge command reports frozen-answer sample diagnostics; those are not scores for fresh retrieval contexts. Evidence completion is a retrieval diagnostic, not answer accuracy. An unavailable value is `n/a`, never zero.

| variant | dimension | n | scored | exact accuracy | evidence complete |
|---|---|---|---|---|---|
| full | extraction | 8 | 8 | 1.000 | 1.000 |
| full | multi_round | 8 | 8 | 0.000 | 1.000 |
| full | temporal | 8 | 8 | 0.750 | 1.000 |
| full | knowledge_updates | 8 | 8 | 0.750 | 1.000 |
| full | abstention | 10 | 10 | 0.900 | n/a |
| cosine-only | extraction | 8 | 8 | 0.875 | 1.000 |
| cosine-only | multi_round | 8 | 8 | 0.000 | 0.875 |
| cosine-only | temporal | 8 | 8 | 0.875 | 1.000 |
| cosine-only | knowledge_updates | 8 | 8 | 0.875 | 1.000 |
| cosine-only | abstention | 10 | 10 | 0.900 | n/a |
| no-rerank | extraction | 8 | 8 | 0.875 | 1.000 |
| no-rerank | multi_round | 8 | 8 | 0.000 | 1.000 |
| no-rerank | temporal | 8 | 8 | 0.750 | 1.000 |
| no-rerank | knowledge_updates | 8 | 8 | 0.875 | 1.000 |
| no-rerank | abstention | 10 | 10 | 0.900 | n/a |

| variant | scored / total | unrecorded contexts | correct abstention | wrong refusal | answer abstention | empty retrieval on no-gold |
|---|---|---|---|---|---|---|
| full | 42/42 | 0 | 0.900 | 0.156 | 0.333 | 0.000 |
| cosine-only | 42/42 | 0 | 0.900 | 0.156 | 0.333 | 0.000 |
| no-rerank | 42/42 | 0 | 0.900 | 0.062 | 0.262 | 0.000 |

## Measurement conditions

- Fixed 30-candidate shortlist, ten returned ranks, 900-token packed-context budget. Full is hybrid → rerank → composite/MMR; no-rerank removes only the reranker. Cosine-only retains the same temporal and namespace constraints.
- Models and every unique query are warmed before timing. Query embeddings use a shared in-process cache; reranker scores are cold for the first request. Paired retrieval/ability questions reuse one retrieval, so latency samples are unique. p95 includes database search and all retrieval stages; excludes startup, loading, packing and answering. This is a single-pass local measurement, not a load benchmark.
- Tokens use the project's character estimator, not a provider tokenizer. The corpus is authored and paired suites are correlated. No thresholds were tuned on this test split.
- JSON includes item rankings, packed evidence, costs, optional raw answers and response usage. Model failures count as wrong answers. Missing/corrupt baseline recordings abort; new contexts remain unscored in replay mode. No semantic judge was called and no Phase 8 exit target is claimed.
