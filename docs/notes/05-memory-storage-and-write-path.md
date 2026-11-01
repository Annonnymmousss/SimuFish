# A memory store that can be asked about the past
**Phase:** 5 · **Date:** 2026-11-01 · **In progress:** 5.1–5.3 landed

## What problem does this solve?
An agent that remembers everything it has ever seen behaves worse by round 20
than one that remembers nothing, because the thing it needs is buried under a
hundred things it does not. Phase 5 is the storage underneath a memory that
*reconciles* — one that can say a price was 1,100 in round 3 and is 900 now,
without losing either fact, and can be asked which it believed at the time.

This note records the parts that are built: the schema (5.1), the embedding
service (5.2) and the index engineering (5.3). The write path and the load
harness follow.

## The schema (5.1)

```
memories ─────┬── valid_from / valid_to   (rounds: when it was true)
              ├── ingested_at             (timestamp: when we learned it)
              ├── superseded_by ──┐
              ├── embedding halfvec(384)  │ a self-reference, so revision is a
              ├── search tsvector (gen.)  │ chain rather than a deletion
              └── dedupe_key ─── unique (run_id, agent_id, dedupe_key)
memory_links      derived_from / contradicts / merged_into
beliefs           unique (run, agent, subject, predicate) — revision is an UPDATE
agent_core_memory one bounded block per agent, in every prompt it sends
embedding_cache   (text_sha256, model) → vector
```

**Two clocks, not one.** `valid_from`/`valid_to` are rounds — world time, when the
remembered thing was true. `ingested_at` is a timestamp — system time, when the
system learned it. An append-only store has only the second, which is why it
cannot distinguish "was true then" from "is true now": the row that says the
price is 1,100 and the row that says 900 are both simply *present*, and retrieval
picks whichever embeds closer to the query. Closing a row instead of deleting it
is what makes `as_of(4)` answerable after round 6 has replaced it, and that is
not an audit feature — it is the difference between an agent acting on the
current price and an agent acting on a coin flip between two prices.

**Namespace discipline is structural.** `MemoryRepository` takes its
`(run_id, agent_id)` as a **constructor argument** and has no method that accepts
either id; every read goes through one `_scoped()` helper. The reason it is built
this way rather than documented as a convention: cross-agent leakage invalidates
every result the simulator produces, and it is *silent*. An agent acting on what
a rival privately knew looks exactly like an agent inferring unusually well. A
convention is one forgotten `where` clause away from that, and the forgotten
clause produces plausible output, so nothing fails. The cost is deliberate — two
agents means two repositories, and the one legitimate cross-namespace caller (the
re-embedding tool) gets its own obviously-named script instead of an optional
argument that would weaken the guarantee for everyone.

The property is tested the only way that means anything: a repository scoped to
one agent asking for another agent's row **by primary key**, and getting nothing.

**`halfvec(384)` over `vector(384)`.** 768 bytes a row instead of 1,536, which
halves the HNSW index as well — and an index that fits in memory is the whole
reason retrieval is fast. The recall cost is 5.3's measurement, but the precision
cost is already measured below.

**No HNSW or GIN index in the migration.** Both belong after the bulk load:
building HNSW before inserting 50k rows is slower *and* produces a worse graph.
What the migration does create are the two indexes a correctness property leans
on — the `(run_id, agent_id, round)` namespace index, and a partial index over
open memories, which by round 20 are a minority of rows.

**The dedupe key deliberately excludes the round.** It is
`hash(agent, sorted source events, normalised text)`. A replayed round recomputes
the same key and must therefore collide — that is what makes replay idempotent
without the write path reading before it writes. Insertion is `ON CONFLICT DO
NOTHING` rather than a prior `SELECT`, because two workers can both find nothing
and both insert; the unique constraint is the only arbiter that cannot be raced.

## The embedding service (5.2)

```
embed(texts) ─▶ sha256 per text ─▶ dedupe within batch ─▶ one SELECT ... IN (...)
                                                             │
                                        hits ◀────────────────┤
                                                              └─▶ misses ─▶ model
                                                                      │
                                                        ON CONFLICT DO NOTHING
```

**fastembed already returns unit vectors**, measured rather than assumed: the norm
of a `bge-small-en-v1.5` vector is 1.000000 for a one-character text and for a
900-character one. Normalisation stayed in the code anyway, because the guarantee
being made is "every vector leaving an `Embedder` has norm 1" — which is what
lets cosine distance and inner product be the same ranking — and that guarantee
has to survive the day the model is swapped for one that does not normalise.

**The cache key is `(sha256 of the exact text, model)`.** A hash of the input is a
fact about the input, so a cache keyed that way can never serve a stale answer.
It is deliberately *not* normalised, unlike `dedupe_key`: two spellings of one
observation are the same memory but two different model inputs, and hashing them
together would serve one's vector for the other. The model is in the key because
the same sentence under a different encoder is a different vector, and conflating
them is how a re-embedding silently half-finishes.

**The cache saves twice.** The store removes work repeated across rounds and
across runs; in-batch deduplication removes work repeated inside one call, which
matters because sixteen agents observing one event compress it to the same
sentence. The two are counted separately — `hits` and `deduped` — because a
single hit-rate number would hide which mechanism was doing the work.

### Numbers, on this machine (Apple Silicon, onnxruntime CPU)

| batch | texts/s | per text | 1,000 texts |
|------:|--------:|---------:|------------:|
| 1     | 165     | 6.04 ms  | 6.0 s |
| 8     | 357     | 2.80 ms  | 2.8 s |
| 32    | **383** | 2.61 ms  | **2.6 s** |
| 128   | 364     | 2.74 ms  | 2.7 s |
| 1,000 | 351     | 2.85 ms  | 2.9 s |

Model load: 320 ms, once, at startup.

| 1,000 texts         | cold    | warm  | speed-up |
|---------------------|--------:|------:|---------:|
| in-memory cache     | 2,859ms | 1 ms  | 4,568× |
| Postgres cache      | 3,088ms | 48 ms | 64× |

Three things follow from these, and they are decisions rather than trivia:

- **Embedding belongs inline in the round, not in a worker.** A round is sixteen
  agents and a handful of observations each — call it 50 texts, so about 140 ms.
  That is a fraction of one model call. A background worker would add a queue, a
  failure mode and a "vector not ready yet" state to save a tenth of a second.
- **Batch per round, never per agent.** Throughput at batch 1 is 165 texts/s
  against 383 at batch 32 — the same work costs **2.3× more** when handed over
  one text at a time. Sixteen separate single-text calls is the obvious way to
  write the write path and the wrong one.
- **The Postgres round trip is worth making.** 48 ms to answer 1,000 texts from
  the database against 2,859 ms to embed them: 64× even including network and
  deserialisation. There is no batch size at which checking first loses.

**What half precision actually costs.** Over 200 vectors, storing and reading back
through `halfvec` moves a vector's similarity *with itself* by a median of
**2.4 × 10⁻⁵** and at most **1.1 × 10⁻⁴**. For that to reorder two results, the
two would have to be closer together than 10⁻⁴ in cosine — which is a tie being
broken arbitrarily, not a ranking being corrupted. (The honest version of this
claim is 5.3's recall-against-brute-force measurement; this bounds the storage
error, not the index's.)

**A cache hit stores exactly what a miss would have stored**, which is the
property that makes the loss acceptable rather than merely small. The memory
column is `halfvec` too, so the vector reaching it is truncated either way: the
cache returns `half(v)` and a fresh embed returns `v`, which the column truncates
to `half(v)`. The round trip is a fixed point — tested, not reasoned about — so
whether a vector came from the cache is invisible in the row it produces.

## Indexes: measure first, and be willing to not build one (5.3)

The question this subphase was supposed to answer was "which `hnsw.ef_search`".
The question it actually answered was **whether this application needs an
approximate vector index at all** — and the answer is no, at a scale it will not
outgrow. That is worth more than a tuned parameter, so here is the reasoning in
the order the measurements forced it.

**Every retrieval is scoped to one agent in one run.** At 50k memories across 16
agents, with roughly a third of rows closed by revision, one agent holds about
2,200 open memories. So the candidate set is not 50,000 vectors; it is 2,200, and
the namespace B-tree from 5.1 is what reduces it. Postgres then orders those
exactly:

| 50k memories, one agent | p50 | p95 | recall@10 |
|---|---:|---:|---:|
| exact scan, namespace B-tree only | **1.1 ms** | **1.2 ms** | 1.000 |

The exit criterion is p95 under 150 ms. The exact scan beats it by two orders of
magnitude before any vector index exists.

**HNSW under that filter is both slower and wrong.** An HNSW search walks its
graph without knowing about `WHERE`, so it collects `ef_search` globally-nearest
candidates and then discards the ~15/16 belonging to other agents:

| `iterative_scan` | `ef_search` | plan | recall@10 | p50 | vs exact |
|---|---:|---|---:|---:|---:|
| off | 20 | hnsw | **0.068** | 0.4 ms | 2.8x |
| off | 80 | hnsw | 0.246 | 0.7 ms | 1.5x |
| off | 160 | hnsw | 0.410 | 1.0 ms | 1.1x |
| off | 320 | hnsw | 0.576 | 1.5 ms | 0.7x |
| off | 640 | hnsw | 0.732 | 2.5 ms | 0.4x |
| relaxed_order | 80 | hnsw | 0.522 | 1.4 ms | 0.8x |
| relaxed_order | 640 | hnsw | 0.732 | 2.6 ms | 0.4x |

Read the first row again: at pgvector's own default neighbourhood, retrieval
returns **one in fifteen** of the correct memories. That is the failure this
subphase exists to prevent, and it is dangerous precisely because it is quiet —
an agent reasoning from a twentieth of its memory produces fluent, confident,
differently-wrong behaviour. Nothing errors. `iterative_scan = relaxed_order`
helps at low `ef_search` (0.068 → 0.522) because it keeps scanning past the
first candidate set, but it plateaus around 0.73 and costs more than the exact
scan it is trying to beat. `hnsw.ef_search` is capped at 1000, so there is no
setting that fixes this.

**The unfiltered case is the one HNSW is built for, and even there it loses.**
Searching a whole run (about 35,000 open rows, no agent filter) is a real access
pattern — the decision inspector, cross-agent analysis — and is the fair test:

| whole run | recall@10 | p50 | vs exact (6.1 ms) |
|---:|---:|---:|---:|
| ef 80 | 0.446 | 0.6 ms | 9.6x |
| ef 320 | 0.718 | 1.4 ms | 4.2x |
| ef 640 | 0.846 | 2.3 ms | 2.6x |
| ef 1000 | 0.902 | 3.4 ms | 1.8x |

To reach 0.90 recall costs 3.4 ms against 6.1 ms exact. A 1.8x speed-up, in
exchange for losing a tenth of every answer, 56 MB of index, and an obligation to
rebuild it after bulk loads. **So no HNSW index is created.** A partial index over
open rows only was also tried: 39 MB instead of 56 MB, and recall 0.508 — smaller,
equally wrong.

**Why recall is so much worse here than the numbers in pgvector's README.** The
corpus matters, and ours is built to match a measurement. Over 135 real sentences
from this project's own documents, `bge-small-en-v1.5` puts *all pairs* in a
narrow band — p1 0.304, median 0.492, p99 0.688 — with the nearest neighbour at
0.304. Real embeddings are not spread out; they are a tight shell, and the gap
between a true match and an also-ran is a few hundredths of a cosine. Benchmarks
on uniform random vectors, where every pair sits near 1.0 and the top-10 is
obvious, report recall that has nothing to do with this. The generator in
`scripts/synthetic.py` reproduces the measured distribution (all-pairs median
0.504) and prints its own statistics beside the real ones on every run.

**GIN behaves in exactly the opposite way, so it is created.** The first FTS
measurement showed no benefit at all — and that measurement was worthless,
because every row of the synthetic corpus contained the search term, so the work
was all ranking and no lookup. With a term in one row in five hundred:

| full-text search | no GIN | with GIN | planner uses it |
|---|---:|---:|---|
| one agent, common term | 1.6 ms | 1.6 ms | no |
| one agent, rare term | 1.3 ms | **0.3 ms** | yes |
| whole run, common term | 6.7 ms | 6.4 ms | no |
| whole run, rare term | 6.4 ms | **0.3 ms** | yes |

4x and 21x on selective terms, 3.9 MB, a 0.1 s build — and the planner uses it
when the term is rare and declines it when it is not. **That contrast is the
lesson of this subphase.** Postgres has statistics for a `tsquery`, so its cost
model knows how selective a keyword is and chooses correctly. It has no way to
know that a *filter* will throw away most of what a vector index returns, so it
chooses HNSW when it should not — and because an approximate index always
returns something, the mistake surfaces as subtly worse answers rather than as a
slow query. A well-behaved index can be created and left to the planner; a
badly-behaved one has to be kept out of the planner's reach.

**Which is what the optimisation fence is for.** `MemoryRepository.nearest()`
restricts to the namespace inside a `WITH ... AS MATERIALIZED` subquery, so the
ordering can only ever run over this agent's open memories. The fence is not
needed today — no vector index exists — but it means adding one later for the
unscoped search cannot quietly degrade per-agent retrieval. Two integration tests
hold that: one checks retrieval is exact with an HNSW index present, and the
other checks the planner *would* have used that index without the fence. The
second exists because the first was written against a 300-row corpus, passed, and
proved nothing: Postgres prefers the exact plan below about 1,000 rows and the
index above about 2,000, so the test corpus sits at 2,500.

### Build costs, for when something does need building

| | 1k | 10k | 50k |
|---|---:|---:|---:|
| insert (one statement per row) | 11k rows/s | 18k rows/s | 18k rows/s |
| HNSW build, `maintenance_work_mem=512MB` | 0.1 s | 0.5 s | 2.9 s |
| HNSW build, default (64 MB) | 0.1 s | 0.5 s | 4.0 s (**1.4x**) |
| HNSW index size | 1.1 MB | 11 MB | 56 MB |
| GIN build / size | 0.0 s / 104 kB | 0.0 s / 872 kB | 0.1 s / 3.9 MB |

Unfiltered, one agent owning everything, HNSW at `ef_search=80`:

| rows | exact p50 | hnsw p50 | recall@10 | build |
|---:|---:|---:|---:|---:|
| 10,000 | 1.5 ms | 0.5 ms | 0.582 | 0.5 s |
| 50,000 | 6.4 ms | 0.7 ms | 0.374 | 2.8 s |
| 200,000 | 18.4 ms | 1.6 ms | 0.252 | 18.5 s |

Note which way recall moves as the corpus grows. The exact scan is linear and
honest — 18 ms at 200,000 rows for a single agent — and linear is good enough for
a very long time: the 150 ms budget is not spent until roughly 1.5 million open
memories for one agent.


## What was got wrong first
- **`postgresql.HALFVEC` does not exist.** The type comes from
  `pgvector.sqlalchemy`, not from SQLAlchemy's postgresql dialect. The error this
  produces at migration time names the attribute, not the import.
- **A generic scoping helper fought mypy for a while.** `_scoped()` has to work
  for `select(MemoryRow)`, `select(MemoryRow.id)` and a count, and typing it
  against any one of those breaks the others. The fix was PEP-695 generics with
  no bound: `def _scoped[T](self, statement: Select[T]) -> Select[T]`.
- **The test double had to learn arithmetic.** Moving normalisation into the
  encoder broke the existing fake, which returned a `list` subclass with no dot
  product. The right fix was to make the double model the numpy operations it
  stands in for, not to move normalisation somewhere less safe — a stand-in that
  cannot normalise is a stand-in that cannot test the guarantee.
- **The startup warm-up nearly seeded the cache.** `build_embedder` embeds the
  word "warm" to force the 70 MB download at boot. Wrapping the cache first would
  have left a row for it in a table meant to hold the corpus; the warm-up now
  runs on the bare model and the wrapper goes on afterwards.
- **The first index benchmark reported an impossible number as a finding.** A
  partial HNSW index from the previous section was never dropped, so the "exact"
  baseline *and* the ground truth it was compared against both came from an
  approximate index — and the table claimed an exact scan of 140,000 vectors in
  1.2 ms. That is roughly 128 GB/s of memory traffic, which is the only reason it
  got caught. Every vector index is now dropped in one place, and each baseline
  asserts its own plan really was exact.
- **Reporting a plan would have caught it sooner, and was added for a different
  reason.** The sweep showed several rows at `recall@10 = 1.000`, which looked
  like an index doing well and was actually the planner declining the index and
  running the exact scan. Recall alone cannot distinguish "found everything" from
  "did not use the thing being measured", so the table now names the plan.
- **An "exact retrieval" test that proved nothing.** It created an HNSW index,
  checked results were unchanged, and passed — on 300 rows, where Postgres never
  chooses the index anyway. The companion test that asserts the planner *would*
  have used it is what makes the first one mean something.
- **Then the corpus that fixed it found a real bug.** Raising the test to 2,500
  rows broke `MemoryRepository.add()`: it built one multi-row `INSERT`, and
  Postgres accepts at most 32,767 bind parameters, so with 17 columns it failed
  above 1,927 memories with a driver error naming neither the limit nor the
  caller. Writes are now chunked at 1,000 rows inside the caller's transaction.
  A round writes tens, so only a benchmark or a bulk load would ever have hit it.
- **Comparing the database's ranking to a full-precision one was the wrong
  yardstick.** The exactness test ranked `halfvec`-stored vectors against
  float64 arithmetic and disagreed at position 7 — where the two candidates'
  true distances differed by 2.4e-5 and half precision carries up to 6e-5 of
  error. The database was exactly right about the vectors it holds; the
  assertion was asking it to agree with a calculation it never performed. There
  are now two tests: exact agreement at stored precision, and a separate one
  stating that full-precision disagreements only ever reorder ties.
- **A raised `maintenance_work_mem` needs a matching `/dev/shm`.** Building HNSW
  with 512 MB failed on a machine with hundreds of gigabytes free: a parallel
  index build sizes a shared-memory segment from that setting, and Docker's
  default `/dev/shm` is 64 MB. `docker-compose.yml` now sets `shm_size: 1gb`.

## Open questions for the rest of Phase 5
- What `hnsw.ef_search` operating point the recall-vs-latency curve justifies, and
  whether iterative scan is needed once retrieval filters by agent (5.3).
- Whether importance scoring per `(round, archetype)` is as good as per agent —
  the roadmap asserts it is, at a seventh of the cost, and 5.4 should check.
- How reconciliation decides `UPDATE` against `ADD` when a new observation is
  merely more specific than an old one, rather than contradicting it (5.4).
