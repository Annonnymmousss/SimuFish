# Evals

Everything here runs with `SIMUFISH_LLM_MODE=replay_only`, so evals cost zero
tokens in CI and produce the same numbers twice.

| suite | what it scores | phase |
|---|---|---|
| `test_importance.py` | the memory-importance scorer, against bands and a calibrated judge | 2.5 |
| `test_extraction.py` | the world builder end to end, against hand labels in `cases/extraction.yaml` | 4.6 |
| `test_extraction_ablation.py` | what the closed type set and the evidence requirement are worth | 4.6 |

## Recording

**Record one module at a time.**

```bash
make record t=tests/evals/test_extraction.py
```

`make record t=tests/evals` re-records the *whole* directory live. That spends
quota on suites that were already fine and, worse, replaces fixtures whose
numbers are quoted in a phase note — the Phase 2 note's κ and first-pass figures
describe the exact recordings in this directory, so overwriting them silently
makes the note describe something that no longer exists. (Learned by doing it.)

Recording writes fixtures only in `live` mode. A `cache_first` run will happily
call a provider on a miss and *not* keep the result, which looks like a passing
suite and then fails in CI.

## Which model a suite records against

The cache key includes the model, so a suite replays only against the model it
was recorded with. The world-builder suites pin theirs in `conftest.py`
(`WORLD_EVAL_MODEL`) rather than inheriting the task policy, because the
production model for `world_build` allows twenty requests a day — not enough to
record a suite once and retry. The pin is by **model**, not by provider: a
provider override leaves a task alone when its model already belongs to that
provider.

What that buys is a gate that catches prompt and pipeline regressions. What it
does not tell you is how the production model scores; that belongs in the phase
note, measured by hand.
