# Memory judge calibration

Status: **scores_refused**; judge `openai/gpt-oss-20b`.

Sampling plan: 30 calibration question groups, six per dimension. Scoring: ten sampled questions, two per dimension; no question group overlaps calibration, including other retriever variants. Sample rates are not population accuracy estimates.

κ: not available; require ≥0.6.

30 human labels and a named reviewer are required; review is pending

| dimension | sampled n | semantic accuracy |
|---|---|---|
| extraction | 0 | n/a |
| multi_round | 0 | n/a |
| temporal | 0 | n/a |
| knowledge_updates | 0 | n/a |
| abstention | 0 | n/a |

| stage | calls | cache hits | response tokens | list-price estimate USD |
|---|---|---|---|---|
| calibration | 30 | 0 | 38878 | 0.005161 |
| sample | 0 | 0 | 0 | 0.000000 |

Costs above are judge-only; answer generation and retrieval remain in the memory-eval report. Replays have zero billable token cost. Verdicts use a brief evidence assessment before the score, independently rotated card/verdict positions and a different actual model family.
