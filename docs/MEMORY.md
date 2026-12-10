# The memory layer, in depth

This is the long-form account of SimuFish's memory: what is stored, how a memory
is written, how eight of them are chosen for a prompt, how memory changes over a
run without losing its history, and what all of that measured. Every constant
below is quoted from the code with a `file:line` reference, and every number from
a results file, changelog entry or phase note named beside it. Where an earlier
note and the current code disagree, this document follows the code.

The phase notes carry the reasoning in the order it happened:
[05](notes/05-memory-storage-and-write-path.md) (storage and write path),
[06](notes/06-hybrid-retrieval-and-reranking.md) (retrieval),
[07](notes/07-temporal-memory-reflection-beliefs.md) (lifecycle) and
[08](notes/08-evaluating-memory.md) (evaluation).

## 1. What it is for, and why it is hand-built

An agent in a 20-round negotiation sees hundreds of events. It needs to answer
questions like "what is Beta charging *now*", "what did I believe at round 3", and
"what did a rival say that I should weigh less" — and it must never see what a
rival privately knows or what happens in a later round. Note 05 states the
failure this guards against: an agent that remembers everything behaves worse by
round 20 than one that remembers nothing, because what it needs is buried.

Three properties drove building it rather than adopting a memory framework:

- **Two clocks.** A memory records when its content was true (`valid_from` /
  `valid_to`, in rounds) separately from when the system learned it
  (`ingested_at`). Revision closes a row instead of deleting it, so "as of round
  4" stays answerable after round 6 replaced the fact.
- **Structural namespacing.** `MemoryRepository` takes `(run_id, agent_id)` as a
  constructor argument and has no method accepting either id; every read goes
  through one `_scoped()` helper (`app/infra/repositories/memories.py:113`).
  Cross-agent leakage is silent — a leaked fact looks like a good inference — so
  it is made hard to write rather than documented as a convention.
- **Measured retrieval.** Each retrieval mechanism was measured on a frozen corpus
  before it was adopted; three were built and then not adopted (§6).

**Framework-agnostic, and enforced.** `app/memory/` sits in the middle of the
layer stack `api/workers → services → agents → memory → llm → infra → core →
domain`. It may import `app.llm`, `app.infra`, `app.core` and `app.domain`, and
nothing above it. Two independent checks fail the build on a violation:

- import-linter's `layers` contract plus a `forbidden` contract named "memory/ is
  framework-agnostic and portable", forbidding `fastapi`, `langchain`,
  `langgraph`, `app.api` and `app.services` (`pyproject.toml:164-167`);
- an AST scan in `tests/unit/test_layering.py:37-45` that additionally forbids
  `starlette` and `app.agents`.

In practice the package goes further than the rules require: no module in
`app/memory/` imports SQLAlchemy. Persistence is reached through small
`Protocol`s (`MemoryStore` in `write.py:117`, `Searchable`/`Fusable` in
`retrieval.py:119-139`), and the SQL lives in
`app/infra/repositories/memories.py`. Its third-party imports are `pydantic`,
`networkx` (world graph) and, lazily, `fastembed` for embeddings and reranking.

## 2. Schema

Migrations `0011`–`0016` create the memory tables; columns below are from the ORM
rows in `app/infra/models.py:157-366`.

```mermaid
erDiagram
    memories ||--o{ memory_links : "source_id / target_id"
    memories |o--o| memories : "superseded_by"
    beliefs ||..o{ belief_events : "payload.belief_id"
    world_semantic_memory ||..o{ run_memory_seeds : "batch_ids"
    memories {
        uuid id PK
        uuid run_id
        string agent_id
        string kind "observation reflection belief semantic summary"
        text text "1..2000 chars"
        halfvec384 embedding "nullable until embedded"
        int importance "1..10"
        int round "recorded round"
        int valid_from
        int valid_to "null = open"
        timestamptz ingested_at
        uuid superseded_by FK
        float decay "0..1"
        int access_count
        int last_accessed_round
        string dedupe_key "unique per run+agent"
        jsonb provenance
        jsonb source_event_ids
        tsvector search "generated"
    }
    memory_links {
        uuid source_id FK
        uuid target_id FK
        string kind "derived_from contradicts merged_into"
        text reason
    }
    beliefs {
        uuid id PK
        string subject
        string predicate
        string object
        float confidence
        jsonb evidence_memory_ids
    }
```

| table | key constraint | purpose |
|---|---|---|
| `memories` | `uq_memories_dedupe (run_id, agent_id, dedupe_key)` | every remembered thing; closed, never deleted |
| `memory_links` | `uq_memory_links_edge (source_id, target_id, kind)`, no self-link | provenance and revision graph |
| `beliefs` | `uq_beliefs_claim (run_id, agent_id, subject, predicate)` | revision is an UPDATE, not a second row |
| `belief_events` | PK = content hash, identity `sequence` | private, durable belief timeline (migration `0016`) |
| `agent_core_memory` | PK `(run_id, agent_id)`, `char_length(block) <= 1000` | the one block in every prompt |
| `embedding_cache` | PK `(text_sha256, model)` | vectors by content hash |
| `world_semantic_memory` | `uq_semantic_batch (world_id, source_run_id, agent_id)`, `facts <= 5` | cross-run learnings |
| `run_memory_seeds` | PK `run_id` | frozen manifest of what a run imported |

`memories` also carries CHECK constraints that encode invariants rather than
validation: `valid_to IS NULL OR valid_to >= valid_from`, `superseded_by <> id`,
`importance BETWEEN 1 AND 10`, `decay BETWEEN 0 AND 1` (`models.py:172-186`).

**Embedding.** `halfvec(384)` (`models.py:35`), from `BAAI/bge-small-en-v1.5`.
Half precision halves row and index size; note 05 measured its cost as a median
self-similarity shift of 2.4e-5 and a maximum of 1.1e-4 over 200 vectors.

**Indexes**, and one deliberately absent:

| index | definition | source |
|---|---|---|
| `ix_memories_scope` | B-tree `(run_id, agent_id, round)` | `alembic/versions/0011_memory_layer.py:118` |
| `ix_memories_open` | partial `(run_id, agent_id) WHERE valid_to IS NULL AND superseded_by IS NULL` | `0011_memory_layer.py:121-127` |
| `ix_memories_search` | GIN on the generated `search` tsvector (`setweight(to_tsvector('english', text), 'A')`) | `0012_memory_indexes.py:56-62`, `0011_memory_layer.py:107-115` |
| `ix_memories_superseded_by` | partial `WHERE superseded_by IS NOT NULL` | `0013_index_superseded_by.py:49-55` |
| HNSW on `embedding` | **not created** | `0012_memory_indexes.py:1-34` |

There is no vector index because every query is scoped to one agent, and an HNSW
index does not know about the `WHERE`. Note 05's measurement at 50k memories:
an exact scan under the namespace B-tree ran at p50 1.1 ms / p95 1.2 ms with
recall@10 1.000; HNSW under the same filter returned recall@10 0.068 at
pgvector's default `ef_search` and plateaued around 0.73 even with
`iterative_scan = relaxed_order`. GIN behaves the opposite way — the planner
uses it only for selective terms (1.3 → 0.3 ms per agent, 6.4 → 0.3 ms per run on
a rare term) — so it is created. To keep a future whole-run HNSW index from
reaching per-agent retrieval, every vector query restricts the namespace inside a
`WITH scoped AS MATERIALIZED (...)` fence (`memories.py:425-471`, `:512-575`).

The `superseded_by` index exists because the self-referencing foreign key made
deleting a run quadratic: 11.14 s for 20,000 rows without it, 83.7 ms with it
(note 05).

## 3. Write path

```text
events ─▶ audience     who may remember it      pure function in app/domain
       ─▶ compress     one sentence, their voice deterministic, no model call
       ─▶ importance   one call per (round, archetype)
       ─▶ reconcile    only if a neighbour is within 0.35 cosine
       ─▶ write        one transaction, chunked inserts, ON CONFLICT DO NOTHING
       ─▶ embed        one batch per agent
```

`MemoryWriter.write_round` (`app/memory/write.py:234`) implements this.

**Audience.** `audience_for` lives in `app/domain/events.py` as a total function of
the event and the roster: public reaches the roster, private only the actor, a DM
the actor and named agents, always intersected with the roster.

**Compression** (`write.py:170-190`) folds whitespace, prefixes the actor's own
events with `I did this: `, prefixes DMs with `Privately: `, and truncates to
`MAX_MEMORY_CHARS = 2_000` (`app/domain/memory.py:64`). It is deterministic
because the dedupe key hashes this text.

**Dedupe key** (`app/domain/memory.py:99-108`): `sha256(agent | sorted event ids |
normalised text)[:48]`. The round is deliberately excluded so a replayed round
collides; insertion uses `on_conflict_do_nothing(constraint="uq_memories_dedupe")`
(`memories.py:142-147`), so the unique constraint, not a prior `SELECT`, is the
arbiter. Note 05's load test replayed all 20 rounds and wrote 0 memories.

**Importance.** `_score` (`write.py:281-307`) collects each archetype's distinct
sentences and makes one `score(archetype, sentences)` call per archetype per
round — with 16 agents over 4 archetypes, a 4x saving, and the Phase 5 exit
criterion (≤ 1 call per round per archetype) is a property of this function. A
sentence missing from the result falls back to `Scored(5, "unscored")`
(`write.py:324`). When the provider is exhausted or unconfigured, the scorer
falls back to a heuristic (`app/agents/importance.py:166-180`): base 4, +2 if the
text starts `I did this:`, +1 if it starts `Privately:`, +1 if it contains a
digit, clamped to [1, 8]. The point is ordering, not accuracy; the reason string
says "Scored by heuristic".

**Reconciliation** (`write.py:381-398`) asks a model `ADD / UPDATE / DELETE /
NOOP` only when one of the agent's `RECONCILE_NEIGHBOURS = 5` nearest memories is
within `RECONCILE_DISTANCE = 0.35` cosine distance (`write.py:79-82`). 0.35 is
derived from note 05's geometry (nearest neighbour ≈ 0.30, unrelated pairs ≈
0.49), not tuned. Round one therefore makes no reconciliation calls. `UPDATE` and
`DELETE` both close the target (`valid_to` = this round, `superseded_by` = the
new row) and link it `merged_into` or `contradicts` (`write.py:366-379`). Closures
apply only to rows actually inserted, so a replay cannot move `valid_to` forward.

**Embedding** is one call per agent batch (`write.py:400-412`), behind a cache
keyed `(sha256(exact text), model)` (`app/memory/embeddings.py:109`), deduplicated
within a batch, and checked against Postgres in one `SELECT ... IN`. Note 05:
165 texts/s at batch 1 versus 383 at batch 32 (2.3x), and a warm Postgres cache
answering 1,000 texts in 48 ms against 3,088 ms cold.

**Why batching matters here.** Embedding and reranking run locally, so they cost
CPU, not quota. Importance and reconciliation are LLM calls on free tiers where
`CLAUDE.md` records Groq's limit at 8,000 TPM and Gemini at roughly 20 requests a
day; one call per archetype rather than per agent, and no call when no neighbour
is close, is what keeps a 16-agent round affordable. Accesses for decay are
buffered and flushed once per round rather than written per retrieval (§5).

**Transactions.** The writer never commits; the service owns one transaction per
round, so memories, embeddings, closures and links land together. Inserts are
chunked at `_INSERT_CHUNK = 1_000` rows (`memories.py:62`) after a 2,500-row test
hit Postgres's 32,767 bind-parameter limit (note 05).

## 4. Retrieval math

The production path, assembled in `app/services/personas.py:85-94`, is:

```text
SituationSummaryStrategy builds (dense text, salient keywords)
  → HybridRetriever       dense + keyword in one SQL statement, fused by RRF, 30 candidates
  → RerankingRetriever    cross-encoder reorders the 30
  → CompositeRetriever    rescaled relevance + recency + importance·decay + social, MMR → 8
  → pack                  ≤ 900 estimated tokens, [m:tag] citations
```

If no embedder is available, recall degrades explicitly to the agent's newest
as-of memories scored `1/(i+1)` (`services/personas.py:75-83`).

### 4.1 Time and scope come first

Every retrieval carries `as_of_round`. The candidate set is defined once, in SQL
(`memories.py:514-521`):

```sql
WHERE run_id = :run_id AND agent_id = :agent_id
  AND round <= :as_of
  AND valid_from <= :as_of
  AND (valid_to IS NULL OR valid_to > :as_of)
```

`superseded_by IS NULL` is deliberately absent: a memory retired at round 11 was
still believed at round 6, and the validity window already excludes anything
closed by then. Both halves of the hybrid search read this one CTE, so the guard
against leaking a future round is written once. The persona turn re-checks scope,
round and validity on every returned memory and raises on a violation
(`app/agents/personas.py:252-258`).

### 4.2 Building the query

`SituationSummaryStrategy` (`app/memory/query.py:206-238`) sends the question
(optionally plus goals) to the dense half and only *salient terms* to the keyword
half. `salient_terms` (`query.py:109-172`) keeps identifiers (anything containing
a digit, `_IDENTIFIER` at `query.py:61`), canonical entity names found in the
text, and capitalised words not in first position; it drops a fixed list of
question scaffolding and words shorter than four characters. Multi-word entity
names are quoted as phrases and terms are joined with `OR` for
`websearch_to_tsquery` (`query.py:175-183`), because that function otherwise ANDs
its terms. A question made only of common words sends nothing to the keyword half.

The production persona passes goals (`agents/personas.py:238-244`); the
evaluated configuration in §6 used `include_goals=False`.

### 4.3 Hybrid search and RRF

Each half ranks the scoped rows with `row_number()` and keeps the top
`candidates` (default 30, `retrieval.py:53`):

```text
vector rank  : ORDER BY embedding <=> query_vector, round DESC, dedupe_key
keyword rank : ORDER BY ts_rank(search, tsquery) DESC, round DESC, dedupe_key
               (only rows where search @@ tsquery)
```

The two are full-outer-joined and fused (`memories.py:559-572`):

```text
rrf(m) = 1/(k + vector_rank(m)) + 1/(k + keyword_rank(m))      k = 60
```

with a missing rank contributing 0. `RRF_K = 60` (`retrieval.py:58`), the
original RRF paper's value, untuned. The largest possible score is `2/61 ≈
0.033`. Ties are common (rank 3 in one half only equals rank 3 in the other
half only), so the final order is `score DESC, round DESC, dedupe_key` — never
the random UUID (§6.5).

Fusion is on rank because cosine distance and `ts_rank` are on different,
differently-distributed scales; choosing a normalisation to add them would
silently choose the weighting (note 06).

### 4.4 Cross-encoder reranking

`RerankingRetriever` (`retrieval.py:409-491`) scores every shortlisted text
against `request.asked` — the question, never a HyDE-style invented query — with
`Xenova/ms-marco-MiniLM-L-6-v2` (`rerank.py:59`) through fastembed. Order is by
raw logit; the stored score is a numerically stable sigmoid
(`rerank.py:161-174`):

```text
confidence(logit) = 1 / (1 + e^(−logit))
```

Results are cached in process, LRU, `CACHE_ENTRIES = 2_048` (`rerank.py:63`), keyed
by `sha256(model, query, each document text in order)` (`rerank.py:75-88`). If the
model is missing, raises, or returns the wrong number of scores, the shortlist
passes through in its original order (`retrieval.py:459-474`).

### 4.5 Composite score and MMR

`CompositeRetriever` (`retrieval.py:267-406`) takes the reranked 30 and scores
each with four additive terms, each in [0, 1] (`scoring.py:214-244`), then selects
greedily with a redundancy penalty (`scoring.py:247-320`):

```text
score(m | q, a, t) =  w_rel · relevance(m)
                    + w_rec · exp(−λ · max(0, t − m.round))
                    + w_imp · (m.importance / 10) · clamp(m.decay, 0.15, 1.0)
                    + w_soc · affinity(a, actor(m))
                    − w_red · redundancy(m, already selected)
```

**Relevance is min-max rescaled over the candidate set** (`retrieval.py:368-399`):

```text
relevance(m) = (s(m) − min s) / (max s − min s)      or 1.0 if all tied
```

where `s` is the upstream score — the rerank sigmoid in production. Without this,
raw cosine spanned only 0.330 across 30 candidates, so relevance at weight 0.35
discriminated over 0.116 while recency at 0.20 discriminated over its full 0.200,
and composite scoring first measured 0.584 nDCG against a 0.685 baseline
(`retrieval.py:372-381`; `docs/results/retrieval-ablation.md`).

**Recency** uses `λ = ln 2 / 20 ≈ 0.0347` (`scoring.py:76-80`): a half-life equal
to the run length, so that for any gap a run can produce, a round-1 memory of
importance 10 still beats a fresh importance-5 memory. The derivation
(`scoring.py:21-44`): the fresh memory's recency advantage is at most
`w_rec·(1 − e^(−λg))`, the old one's importance advantage is `w_imp·0.5`, and with
`w_rec = w_imp` this requires `e^(−λg) > 0.5` for every gap `g ≤ 20`.

**Importance** is `importance / MAX_IMPORTANCE` with `MAX_IMPORTANCE = 10`
(`scoring.py:178-179`, `domain/memory.py:59`), multiplied by decay (§5.4). Decay
touches nothing else.

**Social affinity** (`scoring.py:144-162`): 1.0 (`SELF_AFFINITY`) for the agent's
own actions, the trust table's value for a known actor, otherwise 0.5
(`NEUTRAL_AFFINITY`, `scoring.py:84-88`).

**Redundancy** (`scoring.py:257-282`) is the *maximum*, over already-selected
memories, of `max(jaccard(tokens), cosine(vectors))`. Vectors come from
re-embedding candidate texts through the content-hash cache; if embedding fails,
redundancy falls back to token overlap alone.

**Weights.** `RetrievalWeights` defaults are the PRD's
`(0.35, 0.20, 0.20, 0.15, 0.10)` for relevance, recency, importance, social,
redundancy (`scoring.py:110-115`), each in [0, 1], not required to sum to 1, and
rejected if all four ranking weights are zero. Those defaults measured worst of
all configurations (§6). The weights actually used are:

| where | relevance | recency | importance | social | redundancy |
|---|---|---|---|---|---|
| ablation `TUNED`, Phase 8 eval (`scripts/retrieval_ablation.py:69-71`, `scripts/eval_memory.py:54-56`) | 0.65 | 0.108 | 0.108 | 0.0 | 0.054 |
| persona turns (`app/agents/personas.py:94-100`) | 0.65 | 0.108 | 0.108 | 0.3 × `herd_bias` | 0.054 |

The persona weights are further multiplied by any per-policy
`retrieval_factors` (`agents/personas.py:101-104`).

### 4.6 Packing under a token budget

`pack` (`app/memory/packing.py:139-224`) turns the ranked list into a prompt block:

- **Budget.** `DEFAULT_BUDGET_TOKENS = 900` (`packing.py:48`), converted to
  characters with the same constant the ledger's `approx_tokens` uses —
  `_CHARS_PER_TOKEN = 4` (`app/llm/base.py:17`) — so the limit is 3,600 characters,
  newline separators included.
- **Core block first, unconditionally.** It is bounded at 1,000 characters by the
  schema; a budget smaller than it raises.
- **Whole or absent.** An item that does not fit is skipped and the next is tried;
  nothing is truncated, and nothing better is dropped in favour of something worse.
- **Dedup before budgeting** by normalised text (and, with `preserve_sources`, by
  actor and source-event set).
- **Citations.** Each line is `[m:<8 hex>] (round N) text`
  (`packing.py:123-132`); `TAG_LENGTH = 8` (`packing.py:53`), lengthened on
  collision so a tag is always a prefix of the id. Importance is deliberately not
  shown. `parse_citations` resolves tags by prefix and ignores invented ones.

## 5. Lifecycle

### 5.1 Temporal validity

A changed fact closes its predecessor rather than editing it. Contradiction
detection (`app/memory/contradiction.py`) considers only neighbours within
`CONTRADICTION_DISTANCE = 0.45` (`contradiction.py:58`), of kind observation or
belief, that **share a subject** — salient terms containing a letter, so `PR-4410`
counts and `900` does not (`contradiction.py:103-124`) — and at most
`MAX_CANDIDATES = 4` reach the classifier (`contradiction.py:62`). The degraded
answer is `unrelated`: a missed contradiction is recoverable, a wrong one silently
retires a true memory. Reflections and summaries are never invalidated by an
observation.

The Phase 7.3 exit check (CHANGELOG, Phase 7): a price quoted at round 2, changed
at 6 and again at 10, gives `as_of(3)` = 1,400, `as_of(7)` = 1,100 and
`as_of(12)` = 900, with all three rows still on disk.

### 5.2 Reflection

`should_reflect` (`app/memory/reflection.py:93-128`) fires on whichever comes
first: `DEFAULT_CADENCE_ROUNDS = 4` rounds since the last reflection, or
accumulated observation importance ≥ `3 × MAX_IMPORTANCE = 30`
(`reflection.py:43-47`). Only observations count toward the threshold, so a
reflection cannot trigger the next one. Depth is stored in provenance and capped
at `MAX_DEPTH = 2` (`reflection.py:50`); too-deep sources are filtered
individually. A reflection links `derived_from` to every source, and a cycle
guard refuses itself and anything derived from it (`reflection.py:146-190`). An
insight whose citations cannot be resolved is dropped rather than stored uncited
(CHANGELOG 7.1).

After new reflections, the agent may keep, append to or replace its core block
through guarded tools that refuse any six-word run copied from another agent's
private memory (`_QUOTE_WINDOW = 6`, `app/agents/tools/core_memory.py:60`).

### 5.3 Consolidation and compaction

`app/memory/consolidation.py` merges and compacts; neither deletes.

- **Merge**: pairs of the same `kind` within `DUPLICATE_DISTANCE = 0.05`
  (`consolidation.py:47`; SQL at `memories.py:677-693`) are grouped by union-find.
  The survivor is highest importance, then earliest round (`consolidation.py:159`),
  and inherits the union of source events; the others are closed and linked
  `merged_into`.
- **Compaction**: once at least `MIN_COMPACTION_BATCH = 5` observations are older
  than `DEFAULT_COMPACTION_WINDOW = 8` rounds (`consolidation.py:51-54`), a model
  writes one `summary` memory; the originals are closed as of the compaction round
  and linked, so as-of queries about earlier rounds still return the detail. A
  gate checks that every fact the summary claims to keep appears in its text;
  there is no fallback summary.

Merges run before compaction so a summary does not count one fact three times.

### 5.4 Beliefs and revision

`app/memory/beliefs.py` implements PRD §7.4's `confidence ± α · trust ·
evidence_strength`:

```text
α(skepticism) = 0.30 + skepticism · (0.08 − 0.30)            (beliefs.py:138-148)
strength      = importance / 10                              (beliefs.py:151-159)
step          = α · clamp(trust, 0, 1) · clamp(strength, 0, 1) (beliefs.py:167-177)
proposed      = clamp(confidence ± step, 0.05, 0.95)
```

Constants (`beliefs.py:50-70`): `NEUTRAL = 0.5`, `HYSTERESIS_BAND = 0.08`,
`MIN_STEP = 0.02`, `MIN_CONFIDENCE = 0.05`, `MAX_CONFIDENCE = 0.95`,
`ALPHA_CREDULOUS = 0.30`, `ALPHA_SKEPTICAL = 0.08`.

Hysteresis (`beliefs.py:180-218`): a step below 0.02 changes nothing. Movement
within a side is free. A step that would cross 0.5 but land less than 0.08 past
it instead rests at 0.5 (if the belief was held) or 0.48 (if not), so a flip costs
two comparable pieces of evidence. Evidence that carried weight is appended to
`evidence_memory_ids` even when confidence is at a clamp, and evidence already
listed is ignored (`beliefs.py:221-293`). The service locks the belief row,
applies the evidence, and writes the belief and its `belief_events` row in one
transaction (note 07).

Trust plays opposite roles in retrieval and revision: weighting *retrieval* by
first-hand source measured worse (§6), while weighting *belief movement* by who
said it is the point (`beliefs.py:29-35`).

Calibration (`beliefs.py:306-351`) is a Spearman rank correlation between
confidence and evidence count, with tied ranks averaged.

### 5.5 Decay

Forgetting is a weight, never a delete (`app/memory/decay.py:53-75`):

```text
idle  = max(0, t − (last_accessed_round or recorded_round))
decay = clamp( e^(−0.06 · idle) · (1 + 0.22 · ln(1 + access_count)), 0.15, 1.0 )
```

`IDLE_LAMBDA = 0.06` (a half-life of about 11.6 rounds), `ACCESS_BOOST = 0.22`,
`MIN_DECAY = 0.15`, `MAX_DECAY = 1.0` (`decay.py:41-50`). The floor exists because
zero would be an absorbing state. Accesses are buffered per `(memory, round)` in
`AccessLog` and flushed once per round by `MemoryService.settle_round`
(`app/services/memory.py:634-674`), which also recomputes decay for every memory
in SQL (`memories.py:864-903`), since memories decay by *not* being touched.

With the tuned importance weight, decay's maximum effect on any score is
`0.108 × (1 − 0.15) ≈ 0.092` (CHANGELOG 7.6).

### 5.6 Carrying memory across runs

At completion, a run distils at most five cited learnings per agent
(`facts` max length 5, `app/domain/semantic.py:29`) into `world_semantic_memory`,
scoped to the immutable world version **and** the original agent. A new run
imports them only with `carry_memory=True`, taking at most four nonempty batches
from other runs (`app/infra/repositories/semantic.py:45`). Imported rows are
`kind = "semantic"`, round 0, text prefixed `Prior simulation learning:`, with the
source run in provenance and an empty current-run event list
(`app/services/semantic.py:110-130`). A `run_memory_seeds` manifest is written
even for an empty import, so a replay cannot inherit learnings published after
the run started. Imported memories are excluded from distillation.

## 6. Benchmarks

Three instruments, used in order: a 50k-row load harness (Phase 5), a small
hand-labelled golden run for the ablation (Phase 6), and a larger authored
reference scenario with held-out probes (Phase 8). Numbers from different
instruments are not comparable — in particular Phase 6's P@5 is normalised by
`min(5, labels)` and Phase 8's is not.

### 6.1 Storage at scale (note 05)

| measurement | value |
|---|---|
| memories written through the real write path | 50,982 at 2,635/s |
| single-agent retrieval p50 / p95 / worst of 200 | 3.4 / 3.6 / 5.1 ms (budget 150 ms) |
| agents checked for leakage by primary key | 16, 0 leaks |
| memories written by a full replay | 0 |
| exact scan vs HNSW (`ef_search` 20) under agent filter, recall@10 | 1.000 vs 0.068 |
| run delete, 20,000 rows, without / with `superseded_by` index | 11.14 s / 83.7 ms |

The harness used the heuristic importance scorer and synthetic vectors fitted to
the measured embedding distribution, with reconciliation off; it measures storage,
not judgement.

### 6.2 Ablation on the Phase 6 golden run (`docs/results/retrieval-ablation.md`)

36 memories, 4 agents, 12 rounds; 16 probes; window 30, top 8, RRF k = 60.

| configuration | P@5 (norm.) | Recall@10 | nDCG@10 | tokens | p95 ms |
|---|---|---|---|---|---|
| `cosine-only` | 0.719 | 0.771 | 0.685 | 197 | 5 |
| `+social` (PRD weights) | 0.631 | 0.740 | 0.665 | 200 | 13 |
| `hybrid(RRF)` | 0.731 | 0.781 | 0.734 | 199 | 4 |
| `hybrid, built query` | 0.698 | 0.750 | 0.750 | 198 | 3 |
| `hybrid+rerank` | 0.729 | 0.854 | 0.777 | 202 | 31 |
| `hybrid+rerank+MMR` | 0.765 | 0.792 | 0.728 | 214 | 20 |
| `raw-feed query` | 0.300 | 0.333 | 0.206 | 201 | 3 |

What the table settled (same file, and CHANGELOG 6.x):

- Reranking is the largest gain: +0.092 nDCG@10 and +0.083 Recall@10 over cosine.
  Cold rerank latency p50 27.6 ms, p95 31.7 ms, of which the rerank is 24 ms.
- Hybrid fusion is second, +0.049 nDCG, and decisive only on near-miss
  identifiers: `GST-88214` with `GST-88213` present, where two probes went 0.631 →
  1.000 and 0.797 → 1.000 (CHANGELOG 6.2).
- Query construction matters by being got wrong: the raw feed scores 0.206.
  Adding goals to the dense query cost 0.164 nDCG; salient-term keywords repaired
  the OR-dilution regression on two probes, 0.431 → 0.604.
- Composite scoring did not pay on this corpus: 0.757 vs `hybrid(RRF)`'s 0.781 on
  dev and 0.687 vs 0.705 on test; the PRD weights scored 0.613 on test (CHANGELOG
  6.3). Individual terms did rescue their target probes — importance took p02 from
  0.242 to 0.395, redundancy took p12 from 0.125 to 0.330.
- Turning the social term off was worth +0.033 nDCG on dev and +0.037 on test.
- HyDE (0.748) and multi-query (+0.007) were measured and not adopted.
- Packing: median 202 tokens, p95 213, nothing dropped — a quarter of the budget.
- No configuration leaked a future round.
- The P@5 exit criterion (+10 points) was **not met**: +1 point overall.

At window 12 (so the shortlist is a real choice), `hybrid+rerank` reached 0.761
nDCG against `cosine+rerank`'s 0.749 — the only evidence here for the two-stage
design.

### 6.3 Lifecycle checks (note 07, CHANGELOG Phase 7)

| check | result |
|---|---|
| historical price after two changes | correct at rounds 3, 7, 12; all rows retained |
| consolidation, 20-round fixture | 27 → 9 retrievable memories (67%) |
| five fact probes after consolidation | normalised P@5 1.0 → 1.0 |
| packed turn after consolidation | 115 → 123 tokens |
| decay over 20 rounds of probe retrieval | spread min 0.43, mean 0.94; nDCG identical on and off |
| belief calibration | Spearman 1.0 over **three** beliefs |
| live core-memory smoke | `ACCEPT_NOW` → `WAIT_FOR_APPROVAL`, 124-character block |

The decay result is a null result with a stated reason: the memories that decay
are the ones never retrieved, already outside the top eight.

### 6.4 Phase 8 evaluation (`docs/results/memory-eval-2026-11-27.md`, `memory-report.md`)

Authored reference scenario: 20 rounds, 97 events, 359 scoped memories; 50
retrieval probes and 50 ability questions, each split 8 dev / 42 test. Ranking
means use the 32 held-out probes with nonempty gold. Weights were frozen from
Phase 6.

| variant | P@5 | Recall@10 | nDCG@10 | MRR@10 | median context (est. tokens) | retrieval p95 ms |
|---|---|---|---|---|---|---|
| full (hybrid → rerank → composite/MMR) | 0.263 | 1.000 | 0.968 | 0.959 | 225 | 59.5 |
| cosine-only | 0.238 | 0.984 | 0.886 | 0.880 | 250 | 2.7 |
| no-rerank | 0.256 | 1.000 | 0.930 | 0.917 | 256 | 17.3 |

Zero visibility violations in every variant. Standard P@5 cannot exceed 0.2625 on
these labels, so the roadmap's P@5 ≥ 0.8 target is unreachable on this
annotation scheme and is reported as unmet, not redefined.

Answers (full variant, strict reference match plus gold citations):

| dimension | n | strict accuracy | evidence complete |
|---|---|---|---|
| extraction | 8 | 1.000 | 1.000 |
| multi_round | 8 | 0.000 | 1.000 |
| temporal | 8 | 0.750 | 1.000 |
| knowledge_updates | 8 | 0.750 | 1.000 |
| abstention | 10 | 0.900 | n/a |

Correct abstention 9/10 in all three variants; wrong refusal on answerable
questions 0.156 for full and cosine-only, 0.062 for no-rerank. Good retrieval did
not produce good answers.

Cost (`memory-report.md`): the 126 recorded answers used 95,592 tokens
($0.035678 at registry list prices); replay is 126 cache hits at zero cost.

### 6.5 Judge validation (`docs/results/memory-judge-*.md`)

The semantic judge is `openai/gpt-oss-20b` hosted by Groq, a different family
from the Gemini answer model, with failover disabled.

| attempt | outcome | calls | response tokens | list-price USD |
|---|---|---|---|---|
| 900-token budget (`-calibration-truncated.md`) | refused: truncated verdict | 20 | 25,770 | 0.003411 |
| 2,048 tokens, human-κ gate (`-calibration-live.md`) | refused: 30 human labels pending | 30 | 38,878 | 0.005161 |
| automated gate, initial recording (`-validation-initial-live.md`) | validated | 60 + 10 | 54,122 + 12,401 | 0.006893 + 0.001563 |
| final refresh (`-validation-live.md`) | validated | 60 + 10 | 54,109 + 12,401 | 0.000250 |

The accepted gate: 30 constructed controls, each in both answer positions,
thresholds fixed beforehand (≥ 90% overall and per class, ≥ 80% per dimension,
≥ 90% position consistency, zero critical false positives). Result: 60/60
correct, 100% position consistency, zero critical false positives. The recordings
total 66,510 billable tokens, $0.008706 (`memory-report.md`); replay is 70 cache
hits. Human κ (≥ 0.6) was made optional by the user on 27 November and has not
been measured; the gate shows rubric adherence on synthetic controls, not
agreement with people.

The ten-question frozen sample (two per dimension) scored 0.5 for extraction,
multi-round and temporal, and 1.0 for updates and abstention. With n = 2, one
decision moves a dimension by 50 points. `docs/results/memory-trends.md` holds two
manual runs, both passing, with identical values. CI fails on a drop of more than
three percentage points.

### 6.6 What was got wrong first

From the notes and changelog, in the order the phases met them:

- **A benchmark that measured the wrong plan.** A leftover partial HNSW index made
  the "exact" baseline approximate, reporting an exact scan of 140,000 vectors in
  1.2 ms. Baselines now assert their own plan (note 05).
- **A test that proved nothing, twice.** "Exact with HNSW present" passed on 300
  rows, where Postgres never picks the index; the corpus is now 2,500 with a
  companion test that the planner *would* use it. A reconciliation test's double
  returned near-orthogonal vectors, so nothing reached the reconciler (notes 05, 06).
- **Ranking on a random UUID.** RRF ties are frequent; tie-breaking on `id` moved
  one probe's nDCG from 0.526 to 0.351 between runs of unchanged code. Switching
  to `(round DESC, dedupe_key)` was itself worth +0.024 nDCG (note 06).
- **Weights that did not mean what they said** (the 0.330 cosine span, §4.5), and
  **λ set to tie instead of win**: a 14-round half-life made the terms exactly
  equal at a 14-round gap.
- **A fixture missing actors** inflated the importance term's gain on p02 from
  0.153 to 0.28.
- **HyDE text sent to the cross-encoder** took nDCG to 0.591 against 0.777, until
  `RetrievalRequest` split `query` from `question`.
- **Hysteresis that froze beliefs.** Applying the band to every result rather
  than only to crossings pinned a 0.55 belief forever; only a sequence test showed
  it (CHANGELOG 7.4).
- **Evidence counted twice on replay.** Deduplicating the evidence list did not
  stop the same evidence moving confidence again (note 07).
- **`as_of()` ignored the recorded round**, so a round-20 summary with
  `valid_from = 1` appeared in an as-of-round-4 query (CHANGELOG 7.2).
- **Compaction that added a row.** "Originals retained" first meant retained in
  retrieval, giving a 19% reduction against a 25% criterion (CHANGELOG 7.2).
- **Subject scoping on bare numbers.** "Beta charges 900" and "Gamma charges 900"
  shared the term `900`; subjects now need a letter (CHANGELOG 7.3).
- **Replay keys that were not portable.** Stable citation ids did not make fresh
  numerical rankings identical across machines; unrecorded contexts are now
  explicitly unscored rather than borrowing old answers (note 08).

## 7. Limits and open questions

- **The Phase 6 corpus is smaller than the candidate window.** `buyer_1` holds 27
  memories against a window of 30, so `cosine+rerank` and `hybrid+rerank` were
  bit-identical; the two-stage design rests on one window-12 comparison. A golden
  run of a few hundred memories per agent is the follow-up both notes name.
- **Production uses a configuration Phase 6 did not adopt.** Composite/MMR scoring
  after reranking measured 0.728 against 0.777 for rerank alone on the Phase 6
  corpus, yet it is the production and Phase 8 "full" path, and Phase 8 did not
  ablate it separately. Persona turns also use a non-zero, trait-driven social
  weight with a real trust table, which no memory benchmark has measured.
- **Retrieval cannot abstain.** Top-k returns k; relevance rescaling guarantees a
  candidate at 1.0 even when nothing is relevant (probe `p14`).
- **Answers lag retrieval.** Recall@10 1.0 sits beside strict multi-round accuracy
  of 0 and a wrong-refusal rate of 0.156.
- **P@5 targets are unreachable on sparse labels** (ceiling 0.2625), and the
  semantic sample is n = 2 per dimension.
- **No human agreement for the judge.** Constructed controls only.
- **Decay is unproven.** It changed no ranking on corpora where nothing competes
  for the returned slots.
- **Importance per archetype** is affordable; whether it matches per-agent scoring
  is unmeasured. Reconciliation decisions are stored with reasons but not graded,
  and `RECONCILE_DISTANCE = 0.35` is derived rather than validated.
- **Belief calibration** rests on three beliefs.
- **The heuristic importance fallback** has not been compared with model scores.
- **Scale.** The exact scan is linear — 18.4 ms at 200,000 rows for one agent —
  and note 05 estimates the 150 ms budget is reached around 1.5 million open
  memories per agent. Beyond that, the HNSW DDL is in migration `0012`'s
  docstring, to be built after bulk load and kept behind the fence.
