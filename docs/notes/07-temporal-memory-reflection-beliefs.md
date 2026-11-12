# Memory that changes without rewriting its history

**Phase:** 7 · **Date:** 2026-11-12 · **Implementation through 7.7; exit criteria still open**

## What problem does this solve?

Keeping old facts is insufficient: an actor must distinguish a superseded price
from a current one, a conclusion from its evidence, and a prior simulation's
learning from something that happened in this run. Memory lifecycle makes those
distinctions while preserving the rows needed to explain an earlier decision.

## How it works

Reflection asks questions, retrieves evidence and writes cited insights, with
depth and cycle guards. Consolidation merges duplicates and compresses older
rounds into summaries without deleting their originals. Contradictions close a
fact's validity interval; belief revision applies evidence with trust, bounded
confidence and a hysteresis band. Core-memory tools provide bounded, audited
self-editing, although updating that block after reflection awaits runtime agents.
Decay reduces importance influence as memories go unused, with a recoverable floor.

Cross-run learning uses a **separate world store, still partitioned by agent**.
Completion distils up to five learnings from at most thirty eligible, currently
valid memories per actor. Each learning cites existing memories and their original
events. Imported semantic memories are excluded from re-distillation.

With `carry_memory=True`, startup copies the latest four nonempty batches into
round zero. The copies retain source-run provenance and explicitly say they are
prior simulation learnings. Original event ids stay out of the current-run event
list. A startup manifest freezes the batch selection, roster and carry setting,
including an empty selection, in the same transaction as the imported memories.
The run graph invokes startup before turns and distillation at final resolution.

## The code that matters

```python
seed = await session.get(RunMemorySeedRow, run_id)
if seed is not None:
    _matches(seed, world_id, roster)
    if seed.carry_memory != carry_memory:
        raise ValueError("carry_memory cannot change after a run starts")
    return 0
```

The transaction holds a per-run advisory lock before this check. The marker is
the important part: deduplication alone cannot freeze a snapshot when newer
world learning arrives between the original start and its replay.

## Numbers

Earlier subphases measured 27 retrievable memories compressed to 9 (67%), with
28 rows retained on disk; three successive prices remain answerable at the
correct historical rounds. Belief evidence/confidence rank correlation was 1.0
over only three beliefs. Decay changed no rankings on the current small corpus;
its maximum score influence is 0.092. These are limited experiments, not a claim
that the entire lifecycle improves simulation outcomes.

7.7 adds 27 tests (12 unit, 15 Postgres integration). The two-run graph test proves
that completion publishes a cited learning, the next opted-in run retrieves its
round-zero copy, and final token spend includes the distillation call. Separate
tests prove zero imports with carry disabled, world/agent isolation, concurrent
startup/completion safety, frozen empty and nonempty snapshots, and rollback.
The full `make check` passed **1,088 tests with no skips**, including database
tests and retrieval evaluations. A live Gemini distillation smoke returned one
learning with valid source memory and event ids; this checks the prompt/provider
path, not general learning quality. All lint, type and architecture checks pass.

## What I got wrong first

A startup with no world learning looked like it needed no record. It does: without
one, resuming that run later would import another run's freshly published lessons,
silently changing its starting conditions. Also, distilling after the final token
rollup leaves the run's last model call out of graph spend; the order is reversed.

## What I'd do differently at 10× scale

Move distillation outside long database transactions using durable reservations,
replace fixed recent-batch selection with evaluated conflict-aware selection,
and validate stable actor identities before carrying knowledge across rosters.
The run UI warning, core-memory behavior measurement and remaining Phase 7 exit
criteria are still outstanding. Phase 8 needs a larger held-out corpus before
these mechanisms can support broader quality claims.
