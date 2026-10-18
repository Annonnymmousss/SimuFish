# Durable orchestration
**Phase:** 3 · **Date:** 2026-10-18

## What problem does this solve?
A 15-round run with 16 agents makes a few hundred model calls over twenty minutes on
free-tier limits. Three things must therefore be true, and none of them is true of a
loop that calls an LLM: a crash must cost one node rather than the run, a human must
be able to stop it in the middle and change what it found without the process holding
a connection open for a day, and two runs that differ by one intervention must be
comparable without paying for both from scratch. Phase 3 is the difference between
"I called a model in a loop" and a run being a durable object.

## How it works
State is the whole design. LangGraph checkpoints after every node and *replays* nodes
after a crash or a fork, so every channel is defined by what happens when it is
written twice, or written by sixteen branches at once:

```
                     ┌─ reducers ──────────────────────────────────────┐
config       write-once   (a different seed mid-run raises)            │
events       append + dedupe by a **derived** id                       │
pending_actions append, keyed (round, agent_id), first write wins       │
metrics      per-key merge        round/tokens_spent  forward-only     │
                     └─────────────────────────────────────────────────┘

world build:  extract → relations → resolve → rules → ⏸ interrupt ⇄ apply_review
round:        plan ──Send×N──▶ turn ──▶ resolve (deferred) ──▶ plan | END
```

- **Checkpointing** writes to the application's own Postgres, `thread_id = run_id`,
  under `durability="sync"` — measured at 0.90 ms per node against nodes that cost
  seconds. LangGraph owns its three tables; Alembic owns ours.
- **An interrupt is not an early return.** `await_human_approval` stops mid-node; the
  checkpoint records a graph waiting on a person. Resuming re-runs the node and
  `interrupt()` hands back the answer. A reviewer's edits are merged field by field
  and recorded as provenance; a round that is refused is refused whole.
- **A fork copies a checkpoint into a new thread**, with every channel version, so the
  copy owns its data. Branching in place was rejected: one `thread_id` would name two
  lineages and neither side of an A/B would have an address.
- **Fan-out is a value, not a shape.** `Send` builds one branch per agent from state.
  The fan-in is `defer=True` so it waits for the whole frontier, not for the first
  branch to arrive.
- **One queue, and it is the router's.** The graph is compiled without a concurrency
  cap. The rate limiter is the only component that knows about RPM, TPM, daily quotas
  and failover, so it is the only one that should be holding calls back.

## The code that matters
Every hard-won rule in the phase is in one reducer:

```python
def append_actions(current, incoming) -> list[PendingAction]:
    merged = list(current or [])
    seen = {(a["round"], a["agent_id"]) for a in merged}
    for action in incoming or []:
        key = (action["round"], action["agent_id"])
        # Order-independent across sixteen branches, and a replayed branch
        # cannot overwrite the decision the run already recorded.
        if key not in seen:
            seen.add(key)
            merged.append(action)
    return merged
```

Replace-on-write would raise under fan-out. Last-write-wins would keep whichever
branch the event loop happened to finish last. Keyed-and-first-wins is the only
option that is both parallel-safe and replay-safe, and it only works because the
*key* is derived from the round rather than generated.

## Numbers
| | |
|---|---|
| checkpoint cost per node | `sync` 0.90 ms · `async` 0.75 ms · `exit` 0 (and useless) |
| crash test | `kill -9` mid-node → resumed at that node, 5 steps, **exactly 5** side-effect rows |
| 20-round, 16-agent state | **29.6 KB** against a 256 KB budget |
| fork at rule derivation | **1** model call vs 4 to re-run the scenario |
| live 16-agent round (Groq, 8,000 TPM) | 16 calls, 11,740 tokens, **32.1 s**, 0 retries, 0 failovers, 0 escaped 429s |
| tests | 480, of which 38 are evals |

The live round is the exit criterion in its honest form: sixteen branches started at
once, the first eight returned within three seconds, and the rest arrived about six
seconds apart as the TPM bucket released them. Nothing in the graph throttled
anything; the limiter stretched a round that wanted 11,740 tokens through a bucket
that allows 8,000 a minute.

## What I got wrong first
**I designed the state before I had a fan-out, and two channels were wrong.**
`pending_actions` was replace-on-write with the comment "each is owned by exactly one
node per round" — true until a round is sixteen branches, at which point LangGraph
refuses the write outright. Worse was `tokens_spent`, a forward-only maximum: sixteen
branches each reporting what they spent would have recorded the largest single turn
and called it the round's cost. It is now reconciled once per round from the ledger by
the fan-in node, which is a decent argument for having a fan-in node at all. The 3.0
reading question "why does parallel fan-out require a reducer?" had a better answer
than I gave it: not because the framework insists, but because the wrong reducer
*accepts* the write and quietly loses data.

**The live fan-out worked perfectly and produced a worthless simulation.** Fourteen of
sixteen agents answered with the same sentence — "Hold the current price and wait for a
competitor to move" — because every branch received the same empty situation and an
`agent_id` of `agent_7`, which says nothing about who they are. The prompt's *When you
do not know* clause told them to wait, and they all correctly waited. Sixteen identical
agents are one agent run sixteen times. That is not a defect in the orchestration; it
is the orchestration working and the content being absent, and it is exactly what
Phase 7 (per-agent memory) and Phase 9 (personas and an action set) exist to supply.
Seeing it made the phase boundary feel earned rather than arbitrary.

**A fork found a bug a fixture never would.** Overriding a channel wrote the value but
not a *version*, and a channel with no version does not exist as far as the graph is
concerned — so the write vanished and the fork reported no parentage. It only surfaced
because the build I forked by hand had been created before that channel existed.

**Smaller traps, each paid for once:** a node's first parameter must be *named* `state`
or mypy produces an unreadable overload dump; graph state must hold plain dicts, since
LangGraph will refuse unregistered types from checkpoints; the checkpointer's own
`aput` indexes `checkpoint_ns` instead of defaulting it; and a graph compiled without a
checkpointer still *pauses* at an interrupt, looking like it worked, with nothing to
resume from.

## What I'd do differently at 10× scale
- **Bound the fan-out at the graph as well**, once a world can have 200 agents. At 16
  the limiter is the only sensible queue; at 200, sixteen thousand queued coroutines
  are their own problem, and `max_concurrency` becomes a memory guard rather than a
  second rate limiter.
- **Make the deferred fan-in checkpoint per branch, not per round.** A round that dies
  on its fifteenth branch currently re-runs all sixteen; the writes are idempotent so
  it is correct, but it is quota I would rather not spend twice.
- **Put a TTL on checkpoint history.** Every node of every fork is a row, and forking
  is cheap enough that it will be done casually. Nothing prunes it today.
- **Treat the turn function as the stable seam it already is.** Phases 7 and 9 should
  be able to deliver a real persona turn without reopening `round.py`, and if that
  turns out not to be true, the fault is in this phase's boundary.
