# Memory that changes without rewriting its history

**Phase:** 7 · **Date:** 2026-11-13 · **Complete: lifecycle backend and exit checks**

## What problem does this solve?

An actor must distinguish an old price from the current one, an insight from its
evidence, and a previous simulation's learning from this run's events. Lifecycle
operations preserve these distinctions without erasing the history needed to
explain an earlier decision.

## How it works

Reflection asks, recalls and synthesises cited insights, with depth/cycle guards.
Consolidation merges duplicates and replaces older spans with linked summaries.
Contradictions close validity intervals; belief revision weighs evidence with
trust and hysteresis. Belief changes now persist as private events atomically
with confidence updates, linked to their predecessor and evidence memory.

After new reflections, the actor chooses keep/append/replace for its bounded core
block. Ordinary tools enforce privacy, size and an atomic audit including cited
reflection ids. A scoped reader supplies the block to the next turn and refuses
foreign/future state. Replay creates neither another edit nor another belief step.

Cross-run learning stays in a separate world-and-agent namespace. Completion
selects up to five cited learnings; opt-in startup imports four nonempty batches
at most. An atomic manifest freezes even an empty import. Previous-run evidence
stays in provenance. A scoped, cycle-safe link walk lets reflections cite their
original events without copying ids into every intermediate row.

## The code that matters

```python
current = await repository.belief_for_update(belief.id)
updated, change = apply_evidence(current, memory, direction=direction, trust=trust)
await repository.upsert_belief(updated)
if change is not None:
    await repository.record_belief_event(change.as_event(run_id=run_id, belief_id=updated.id))
await session.commit()
```

The service locks the current row before revision. The pure policy returns the
unchanged belief for already-used evidence; a failed event write rolls back the
confidence change too. The excerpt omits the validation and unchanged-state guards.

## Numbers and evidence

| Check | Measured result |
|---|---|
| Historical price after two changes | Correct at rounds 3, 7 and 12; all rows retained |
| Consolidation, 20-round fixture | 27 → 9 retrievable memories: 67% reduction |
| Five fact probes after consolidation | Normalised P@5 1.0 → 1.0, no per-probe regression |
| Later reflection retrieval | Both insights returned at round 12; original event reachable |
| Live core-memory smoke | ACCEPT_NOW → WAIT_FOR_APPROVAL; revised block 124 characters |
| Decay on the existing small corpus | No ranking change; maximum score influence 0.092 |

The consolidation/recall tests use controlled vectors and factual labels. They
prove lifecycle correctness, not semantic quality over a population. The live
smoke is one controlled pair. Belief calibration's earlier rank correlation of
1.0 used only three beliefs. Phase 8 is where larger held-out evidence belongs.
Final `make check`: **1,108 tests passed, no skips**, with lint, strict types and
all three architecture contracts green. Migration `0016` applies and reverses
in the Postgres integration fixtures.

## What I got wrong first

Deduplicating the evidence list did **not** prevent the same evidence moving
confidence twice. Also, reflections with no copied event ids were excluded from
cross-run learning even though their evidence was correctly linked. Both were
integration gaps that isolated policy tests missed. A startup with no imported
learning still needs a manifest, or replay can silently inherit newer knowledge.

## What I'd do differently at 10× scale

Cache/batch provenance walks, reserve distillation outside long transactions, and
evaluate conflict-aware learning selection. Core-memory effects across personas
remain in 9.5; runtime composition in 10.7; carry-memory UI warnings in 13.2. These
are explicit downstream tasks, not claims made by the Phase 7 completion marker.
