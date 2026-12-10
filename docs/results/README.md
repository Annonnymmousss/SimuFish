# Results

Every committed measurement, with the command that produced it. Each file
states its own conditions and caveats; read those before quoting a number.
`.json` files beside a report are its raw data.

## Memory and retrieval

| Report | What it measures | Reproduce |
| --- | --- | --- |
| [memory-report.md](memory-report.md) | **Start here.** Phase 8 summary: retrieval ranking on held-out probes, answer quality, judge validation, the regression baseline | `make eval-memory` |
| [retrieval-ablation.md](retrieval-ablation.md) | Phase 6 ablation: baseline → hybrid fusion → composite scoring → reranking → query construction → packing | `make eval-retrieval` |
| [memory-eval-2026-11-27.md](memory-eval-2026-11-27.md) | The full memory eval behind the report | `make eval-memory-full` |
| [memory-eval-2026-11-13.md](memory-eval-2026-11-13.md), [memory-eval-2026-11-13-live.md](memory-eval-2026-11-13-live.md) | Earlier eval runs (replayed and live) | |
| [memory-trends.md](memory-trends.md) | Metric trend across recorded eval runs | `make eval-memory-ci` |
| [memory-judge-validation.md](memory-judge-validation.md), [-live](memory-judge-validation-live.md), [-initial-live](memory-judge-validation-initial-live.md) | Does the LLM judge pass a fixed gate of valid and corrupted controls? | `make eval-memory-judge` |
| [memory-judge-calibration-live.md](memory-judge-calibration-live.md), [-truncated](memory-judge-calibration-truncated.md), [-review](memory-judge-calibration-review.md) | Judge calibration attempts and their review | |

## Agents, robustness and grounding

| Report | What it measures | Reproduce |
| --- | --- | --- |
| [persona-population.md](persona-population.md) | Persona adherence and population diversity | `make eval-personas` |
| [robustness-2026-11-30.md](robustness-2026-11-30.md) | Which conclusions survive nuisance changes (seeds, scheduler, prompt variants); scripted decisions | `make audit` |
| [sensitivity-2026-11-30.md](sensitivity-2026-11-30.md) | Sensitivity curves for one parameter at a time | `make sweep` |
| [grounding-eval.md](grounding-eval.md) | Report claims supported by cited sources; interview accuracy and abstention | `make eval` (replay) |

## Performance

| Report | What it measures | Reproduce |
| --- | --- | --- |
| [performance-2026-12-10.md](performance-2026-12-10.md) | Round latency, SQL per round, loop stalls and memory over full stubbed runs, before and after the 14.1 fixes | `make profile-run` |
