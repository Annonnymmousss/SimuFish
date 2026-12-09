# Performance pass (14.1)

**Date:** 2026-12-10 · **Command:** `make profile-run ARGS="--rounds 60"` ·
**Raw:** `performance-2026-12-10-{before-60,after-60,after-150}.json`

## What was measured

One full managed run: the 8-agent test world, every agent eligible, convergence
halting off. Everything the application runs is real: Postgres 16 with pgvector,
the referee, the LangGraph execution graph and its Postgres checkpoints, persona
deliberation with hybrid retrieval and the local `bge-small` embedder and
MiniLM cross-encoder, broadcast, memory writes and the semantic lifecycle at the
end. Only the language models are in-process stubs. A provider call is a network
wait the event loop spends idle: it adds latency that says nothing about our
code, and it spends free-tier quota. The persona stub posts whenever it is shown
credible evidence, so every round writes memories that later rounds retrieve.

Host: Apple Silicon laptop, Python 3.12, Postgres in Docker. One run per row.
These are single measurements on a laptop, not a benchmark suite, so differences
under about 10% are noise.

## Before and after (60 rounds, 160 memories written)

| | Before | After | Change |
|---|---|---|---|
| Wall time | 12.8 s | 7.7 s | −40% |
| Round latency p50 / p95 / max | 214 / 307 / 339 ms | 134 / 187 / 212 ms | p95 −39% |
| Mean round, rounds 1–10 → 51–60 | 141 → 279 ms | 111 → 139 ms | growth 2.0× → 1.25× |
| SQL statements per round (p50) | 195 | 131 | −33% |
| SQL time in the run | 5.07 s | 3.07 s | −39% |
| SQL time per round, first → last ten | 61 → 113 ms | 44 → 56 ms | |
| Event-loop stall p99 / max | 36 / 48 ms | 6 / 37 ms | none over 50 ms in either |
| RSS after model load → end | 464 → 549 MB | 483 → 540 MB | see memory below |

Over **150 rounds** (400 memories) after the fixes, mean round latency by
25-round block is 113, 151, 167, 171, 154, 160 ms: it rises while retrieval
has more to search and then levels off. p95 was 240 ms. RSS ended at 460 MB
(peak 537 MB) and did not trend upward.

## What was wrong

**1. Every round re-read the whole run history, three times.** The execution
graph's `plan`, `propose` and `deliver` nodes each called `RunService.report()`.
That method loads the full trace: every past round's snapshot, with all its
events, validated through Pydantic, plus the token ledger. The nodes need the
last snapshot (`plan`, `propose`) or the last three (`deliver`, for halting). So
round N did O(N) work: one event validator ran 177,000 times in a 40-round
cProfile. `ExecutionRepository.recent(limit)` now reads only the tail
(`ORDER BY round_number DESC LIMIT n` on the primary key). A new test checks it
equals the tail of the full trace.

**2. The token ledger was summed in Python, twice a round.** Broadcast computed
the run's usage before and after each round with
`TokenUsage.of(entries_for_run(...))`: load every ledger row, then sum. A run's
ledger grows by about a dozen rows a round, so this too got slower every round.
`LedgerSink.usage_for_run` now sums in one aggregate query; a test checks it
equals the Python rollup. The halting graph's spend check uses the existing
`billable_tokens_for_run` aggregate instead of loading entries.

**3. Balances were written one row per statement (N+1 writes).** Saving a round
issued one `UPDATE referee_balances` per (agent, resource): 40 statements every
round for 8 agents with 5 resources. It is now one ORM bulk UPDATE by primary
key (a single executemany).

## What was checked and found fine

- **Indexes.** The 8 costliest SELECT shapes were run through
  `EXPLAIN (ANALYZE, BUFFERS)` after `ANALYZE`, with the parameters they first
  ran with. Today's tables are small, so the planner rightly picks sequential
  scans on some. The profiler therefore re-plans each with
  `enable_seqscan = off`: every one has a usable index (a primary key,
  `uq_beliefs_claim`, `ix_memories_scope`). Execution is 4–40 µs. The remaining
  cost per statement is the round trip, about 0.3–0.7 ms. No index was missing.
  Retrieval's search over the memory table was measured at 50k rows in Phase 5
  (`make bench-index`).
- **Blocking calls.** Embedding and cross-encoder scoring already run in
  `asyncio.to_thread`, as do both model loads. A 10 ms heartbeat records how late
  the loop wakes. Separately, asyncio debug mode (`--debug-asyncio`) names any
  callback that holds the loop past a threshold:
  - At 15 ms over 20 rounds, the only slow callbacks are pure-Python graph-node
    steps (state validation), up to 24 ms.
  - Over 150 rounds, 2 of 3,139 heartbeats were later than 50 ms (max 93 ms).
    One coincides with a 52 ms gen-2 garbage collection, the only GC pause over
    50 ms.

  No synchronous I/O shows up.
- **`gc.freeze()` after startup** was tried. It cut the longest GC pause to 36 ms
  but did not remove the two ~90 ms stalls and raised peak RSS to 681 MB, so it
  was not adopted.
- **Memory.** In tracemalloc between rounds 10 and 50, the Python heap grows by
  1.2 MB, mostly the profiler's own lists. RSS rises and falls in steps of
  20–40 MB: native allocations from onnxruntime and the allocator, not leaked
  objects. The 150-round run ends lower than it started.

## Not in these numbers

- **LangGraph's checkpoint writes** use their own psycopg pool, which the SQL
  counters do not see. They are inside the round latency. Their cost per
  durability mode is in `make bench-durability` (Phase 3).
- **Provider latency.** With real models a round is dominated by provider
  round-trips (hundreds of ms to seconds each, rate-limited). These numbers are
  the floor our own code adds on top.
- **Repeated primary-key loads** of `referee_runs`, `managed_runs` and
  `simulation_executions`, about 15 a round after the fixes. Each node reloads
  its run and checks ownership and the sealed flag, which is deliberate under
  pause, resume and cancel. At about 0.4 ms each they cost about 6 ms a round.
