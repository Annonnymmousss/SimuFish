# Memory judge validation

Status: **validated_sample**; judge `openai/gpt-oss-20b`.

Scoring uses ten held-out questions, two per dimension; no question group overlaps calibration, including other retriever variants. Sample rates are not population accuracy estimates.

Constructed controls: accuracy 1.000; position consistency 1.000; gate passed. This is not human agreement or proof of real-world semantic validity.

Selected validation gate passed.

| dimension | sampled n | judge-rated sample accuracy |
|---|---|---|
| extraction | 2 | 0.500 |
| multi_round | 2 | 0.500 |
| temporal | 2 | 0.500 |
| knowledge_updates | 2 | 1.000 |
| abstention | 2 | 1.000 |

| stage | calls | cache hits | response tokens | list-price estimate USD |
|---|---|---|---|---|
| calibration | 60 | 58 | 54109 | 0.000250 |
| sample | 10 | 10 | 12401 | 0.000000 |

Costs above are judge-only; answer generation and retrieval remain in the memory-eval report. Replays have zero billable token cost. Verdicts use a brief evidence assessment before the score, independently rotated card/verdict positions and a different actual model family.
