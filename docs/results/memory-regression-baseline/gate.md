# Memory regression gate

Status: **passed**.

Drops greater than three percentage points fail. Fresh retrieval is measured separately from frozen-answer sampled semantic diagnostics. No provider calls.


| variant | P@5 | Recall@10 | nDCG@10 | MRR@10 |
|---|---|---|---|---|
| full | 0.262500 | 1.000000 | 0.967751 | 0.959375 |
| cosine-only | 0.237500 | 0.984375 | 0.886025 | 0.879514 |
| no-rerank | 0.256250 | 1.000000 | 0.930435 | 0.916667 |

| frozen answer dimension | n | sampled judge accuracy |
|---|---|---|
| extraction | 2 | 0.500 |
| multi_round | 2 | 0.500 |
| temporal | 2 | 0.500 |
| knowledge_updates | 2 | 1.000 |
| abstention | 2 | 1.000 |
