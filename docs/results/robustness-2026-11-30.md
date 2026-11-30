# Robustness audit

Backend scope: **scripted_controls**. Complete matrix: **True**.

Simulated mechanisms do not establish validity for real populations or bridge the micro-to-macro validity gap. Seeds and matching settings do not guarantee deterministic provider responses. Observed ranges are descriptive, not confidence intervals. Labels apply only to the declared backend, scenarios and tested matrix.

This is a scripted mechanism audit, not evidence of real-model robustness. Model decisions are controlled; nuisance settings and run machinery are exercised.

Plan hash: `74200738b145b36e2b17dbf23b83582cab7cbb16d9a65c5ff2c003a67a942470`

| Conclusion | Label | Evidence |
| --- | --- | --- |
| The intervention raises the terminal Product price | **robust** | Supported by every seed under every required one-factor setting, within this report's scope. |
| The first accepted price change occurs in round 2 | **artifact** | Supported in baseline, but measured counterexamples appear after a nuisance change. |

Counterexample: seed `627044715`, run `d87fc3fb-fc42-4b8f-aeaf-66b718fab56b`, observed `4`, event `d6a7ea5d8b046280f758f8014718ef40ddefa9f26decc6f7aa571d1a24b070e8`.

Counterexample: seed `1267047115`, run `f3284541-bf20-404e-9a5d-6ee1192c27f8`, observed `4`, event `818107072b7ee2a87198cc063a0152a8b2c504b4ab0669b549eb5ce581907332`.

| Setting | Qualified | Divergence round | Issues |
| --- | --- | --- | --- |
| baseline | True | 2 |  |
| scheduler-salience | True | 2 |  |
| scheduler-random | True | 2 |  |
| prompt-p1 | True | 2 |  |
| prompt-p2 | True | 2 |  |
| prompt-p3 | True | 2 |  |
| retrieval-relevance-0.8 | True | 2 |  |
| retrieval-relevance-1.2 | True | 2 |  |
| retrieval-recency-0.8 | True | 2 |  |
| retrieval-recency-1.2 | True | 2 |  |
| retrieval-importance-0.8 | True | 2 |  |
| retrieval-importance-1.2 | True | 2 |  |
| retrieval-social-0.8 | True | 2 |  |
| retrieval-social-1.2 | True | 2 |  |
| retrieval-redundancy-0.8 | True | 2 |  |
| retrieval-redundancy-1.2 | True | 2 |  |
| verbosity-tokens | True | 2 |  |
| verbosity-content | True | 2 |  |
