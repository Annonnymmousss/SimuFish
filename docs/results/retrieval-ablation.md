# Retrieval ablation

One corpus, one set of labels, one command. Every row below is produced by
`make eval-retrieval` against the golden run in
`tests/evals/cases/golden_run.yaml` and the probes in
`tests/evals/cases/retrieval_probes.yaml`.

**Status: baseline, hybrid fusion, composite scoring, reranking, query
construction and packing.** The table is completed in 6.7.

Weights are chosen on the **dev** split (6 probes) and reported on the **test**
split (10 probes), which is the roadmap's own pitfall avoided: a configuration
tuned and reported on the same probes measures its own fitting.

## How to read it

- **P@5** — of the top five returned, what fraction are labelled relevant,
  normalised by what was achievable (a probe with one relevant memory can score
  1.0).
- **Recall@10** — of everything labelled relevant, what fraction reached the top
  ten.
- **nDCG@10** — graded: a direct answer is worth more than useful context, and
  position matters. 1.0 means no better ordering of these labels exists.
- **leaks** — results from a round later than the one the probe was asked in.
  **Not a quality measure.** A retrieval that leaks has answered a different
  question, and it is reported separately so that no configuration can trade
  correctness for a better score.

Macro-averaged over all 14 probes, so the broad probe with six labels counts the
same as an identifier probe with one.

## Results

Everything between the markers is generated. Regenerate with:

```bash
make up && make migrate && make ablate ARGS=--write
```

<!-- ablation:start -->

**All 16 probes, candidate window 30 (the default)**

| configuration | P@5 | Recall@10 | nDCG@10 | tokens | p95 ms | leaks |
|---|---|---|---|---|---|---|
| `cosine-only` | 0.719 | 0.771 | 0.685 | 197 | 5 | 0 |
| `+recency` | 0.698 | 0.771 | 0.689 | 198 | 15 | 0 |
| `+importance` | 0.698 | 0.750 | 0.680 | 200 | 13 | 0 |
| `+social` | 0.631 | 0.740 | 0.665 | 200 | 13 | 0 |
| `hybrid(RRF)` | 0.731 | 0.781 | 0.734 | 199 | 4 | 0 |
| `hybrid, built query` | 0.698 | 0.750 | 0.750 | 198 | 3 | 0 |
| `hybrid+rerank` | 0.729 | 0.854 | **0.777** | 202 | 31 | 0 |
| `hybrid+rerank, built query` | 0.729 | 0.854 | **0.777** | 202 | 30 | 0 |
| `hybrid+rerank+MMR` | 0.765 | 0.792 | 0.728 | 214 | 20 | 0 |
| `raw-feed query (worst case)` | 0.300 | 0.333 | 0.206 | 201 | 3 | 0 |

**Candidate window 12, so the shortlist is a real choice**

| configuration | P@5 | Recall@10 | nDCG@10 | tokens | p95 ms | leaks |
|---|---|---|---|---|---|---|
| `cosine+rerank, question as-is` | 0.762 | 0.781 | 0.749 | 202 | 18 | 0 |
| `hybrid+rerank, question as-is` | 0.771 | 0.812 | **0.761** | 202 | 16 | 0 |
| `cosine+rerank, built query` | 0.762 | 0.781 | 0.749 | 202 | 3 | 0 |
| `hybrid+rerank, built query` | 0.762 | 0.781 | 0.748 | 202 | 15 | 0 |

Embedder `BAAI/bge-small-en-v1.5`, reranker `Xenova/ms-marco-MiniLM-L-6-v2`, 36 memories across 4 agents and 12 rounds, RRF k=60, top-8 returned, packed with a core block.

<!-- ablation:end -->

## How to read the rows

- `cosine-only` is `retrieve_v0`: embed the query, take the nearest eight.
- `+recency`, `+importance`, `+social` add PRD §7.3's terms cumulatively over
  cosine candidates. `+social` is the full PRD weight set.
- `hybrid(RRF)` fuses dense and keyword search by reciprocal rank in one SQL
  statement.
- `built query` sends the question to the dense half and only *salient* terms —
  identifiers and canonical entity names — to the keyword half.
- `hybrid+rerank` reorders a 30-candidate shortlist with a cross-encoder.
- `+MMR` applies the composite score with a redundancy penalty after reranking.
- `raw-feed query` retrieves on the round's public feed, which is what passing
  prompt context into a search function amounts to.

## What the table says

**Reranking is the single largest gain**: +0.092 nDCG@10 and +0.083 Recall@10
over the baseline. It is the only stage that reads the query *together with* each
candidate; everything before it compares representations computed before the
query was known. It costs about 30 ms p95 cold, against a 300 ms budget.

**Hybrid fusion is the second**: +0.049 nDCG. It is decisive on exact lookups of
near-identical strings — a query for `GST-88214` with `GST-88213` in the corpus —
and that is the only place it is decisive.

**Query construction matters most by being got wrong.** Retrieving on the raw
feed scores 0.206 against 0.750. The built query's own gain is small (+0.016) and
concentrated entirely in repairing the regression fusion introduced.

**Composite scoring does not pay on this corpus.** Each term helps the probe it
was designed for — importance rescues the board's price ceiling, the redundancy
penalty fixes the broad "switch or stay" probe, and `+MMR` has the best P@5 of
any row — but every term also perturbs the probes fusion already ranked
correctly, and the totals come out level or below. The PRD's published weights
are the worst scoring configuration measured.

**Nothing leaks, in any configuration.** The as-of predicate lives in the SQL
that builds the candidate set, so no stage can see a future round.

**Token cost is flat.** Every configuration packs to about 200 tokens of a
900-token budget, because the write path compresses observations to one sentence.
Ranking quality is therefore free in context terms here, which will not stay true
once Phase 7 adds reflections.

## Exit criteria

| criterion | status |
|---|---|
| `hybrid+rerank` beats `cosine-only` by ≥10 points P@5 | **not met** — +1 point. The gain is +9.2 nDCG and +8.3 recall; P@5 is normalised by `min(5, labels)` and most probes have one to three labels that cosine already placed in the top five. Meeting it as written needs probes with more labels each, which is a change to the instrument. |
| Ablation table committed, every row reproducible with one command | **met** — `make ablate`, and the table is generated between markers rather than transcribed |
| Packed context ≤900 tokens median, ≤1100 p95 | **met** — median 202, p95 213 |
| Retrieval p95 (including rerank) < 300 ms locally | **met** — 34 ms cold, worst row |

## The caveat that limits two rows

`buyer_1` holds 27 retrievable memories and the default candidate window is 30.
The shortlist is therefore the whole namespace, the cheap stage is bypassed, and
`cosine+rerank` and `hybrid+rerank` come out **bit-identical** — which is how
this was noticed rather than merely suspected. The reranked rows measure a
cross-encoder ranking a small corpus, not a two-stage pipeline.

The second table narrows the window to 12 so the shortlist is a real choice, and
there fusion does feed the cross-encoder a better twelve (0.761 against 0.749).
But notice the other pair: with the *built* query the two converge again
(0.748 against 0.749), because salient-term filtering often sends nothing to the
keyword half — so hybrid degenerates to dense-only. Two improvements that partly
cancel, visible only because both rows are present.

**The fix is a larger golden run**, not a reinterpretation of this one. A corpus
of a few hundred memories per agent would make the candidate window a genuine
shortlist, give P@5 room to move, and let the keyword half matter on more than
two probes. That is the single most valuable thing that could be done to this
measurement, and it is deliberately not being done in the same change that
reports results against the current fixture.

## Packing: the budget is met with more headroom than it tests

Phase 6 caps retrieved context at 900 tokens median and 1,100 p95. Measured over
all 16 probes through the recommended configuration — built query, hybrid
fusion, reranking, with a core memory block prepended:

| | tokens |
|---|---:|
| median | **202** |
| p95 | **213** |
| max | 213 |
| items dropped to fit | **0** |

Comfortably inside, and that says more about the corpus than about the packer.
5.4's write path compresses each observation to one sentence, so eight of them
plus a core block is about 200 tokens — a quarter of the budget. The overflow
path, the drop ordering and the never-truncate rule are therefore exercised by
unit tests with deliberately oversized memories rather than by the probe set.

What the budget would take to actually bind: the schema caps a single memory at
2,000 characters, which is 500 of the 900 tokens, so **two** verbose memories
would fill a context. That cap is what makes the budget bounded at all, and
compression is what keeps real memories far below it. If reflections (Phase 7)
turn out to be paragraphs rather than sentences, this is the number that moves.

Two details worth recording because they are decisions rather than mechanics:

**Citations are eight hex characters, not UUIDs.** `[m:3f8a21c4]` costs about
three tokens; a full UUID costs nine, which is seventy of nine hundred across
eight memories. Collisions lengthen the prefix rather than appending a suffix, so
a tag is always a prefix of its memory's id and resolves without a lookup table —
which also means a model that copies too few or too many characters still points
at the right memory. An invented citation resolves to nothing and is recorded as
such rather than raising, because a model citing something that does not exist is
a finding for the decision inspector, not a reason to lose the turn.

**The rendered line shows the round and not the importance.** The round is what
an agent reasoning about a sequence of events needs. Importance is a retrieval
signal, and putting it in the prompt invites the model to argue with the scorer
instead of using the memory.

## Query construction: the second-largest effect, and it is a loss avoided

Every row above was measured with the probe's question sent as the query. In a
running simulation nothing hands the retriever a well-formed question — an agent
has a feed and some goals, and the query has to be built. 6.5 measures what that
construction is worth, over all 16 probes:

| query sent to the retriever | P@5 | Recall@10 | nDCG@10 |
|---|---|---|---|
| raw feed | 0.300 | 0.333 | **0.206** |
| built: question + goals | 0.658 | 0.719 | 0.586 |
| the question as-is (how rows above were measured) | 0.731 | 0.781 | 0.734 |
| **built: question + salient keyword terms** | 0.698 | 0.750 | **0.750** |
| multi-query (two dense queries, fused) | 0.698 | 0.750 | 0.757 |
| HyDE (hypothetical, fused with the question) | 0.731 | 0.771 | 0.748 |
| HyDE alone | 0.627 | 0.750 | 0.723 |

**Retrieving on the raw feed is catastrophic: 0.206 against 0.750.** This is the
finding that justifies the subphase, and it is worth stating bluntly because the
raw feed is what you get by wiring the prompt's context into a search function —
the obvious implementation. "What do I remember that resembles the last few
things that happened" is not the question an agent needs answered.

**Adding goals to the query costs 0.164 nDCG.** The PRD asks for them, and on
this corpus the goal text is long enough to dominate the embedding, so the query
stops being about the question. Kept configurable, measured, and switched off.

**The win is in the keyword half, and it repairs 6.2's one regression.** The
dense query is identical whether the question is sent as-is or "built" — the only
difference is that the built version sends *salient terms* to the keyword half
rather than every word. On the two probes OR-dilution regressed, that takes nDCG
from 0.431 to 0.604; overall, 0.734 to 0.750. A question made entirely of common
words now sends **nothing** to the keyword half and lets the dense half answer
alone, which it was already doing well.

What counts as salient: identifiers (anything with a digit), canonical entity
names matched as phrases, and capitalised words after the first. A sentence-
initial capital is deliberately *not* treated as a proper noun — "Vendors raised
prices" would otherwise send `Vendors` — and the cost is a proper noun in first
position, which is what the entity list exists for.

**Multi-query and HyDE are measured and not adopted.** Multi-query gains 0.007
nDCG for twice the embedding work and twice the SQL. HyDE is within noise overall
(0.748) though it is the best non-rerank configuration on the held-out split
(0.743 against 0.719) — at the cost of one model call per retrieval, which is 320
calls for a 20-round run with 16 agents, more than the simulation's own
reasoning in some configurations. Neither is worth it here; both are recorded.

### HyDE must not reach the cross-encoder

The sharpest finding in 6.5, and a trap rather than a tuning question. HyDE
replaces the dense query with an invented answer — "Beta Payroll updated the
pricing tier for buyer_2 to 1450 INR per seat" — which is the point: it sits near
real memories in embedding space, and its specifics are expected to be wrong.
Hand that text to a cross-encoder and it scores candidates against a fabrication.
Measured: **nDCG 0.591 against 0.777, worse than not reranking at all.**

`RetrievalRequest` now carries `question` alongside `query`, and every stage that
*reads* the query rather than embedding it uses the former. With that fix HyDE
recovers to 0.777, identical to the other reranked rows. The two had been the
same string for four subphases, which is exactly how this kind of bug survives.

### Once reranking is applied, query construction stops mattering

| with `hybrid + rerank` | nDCG@10 |
|---|---|
| question as-is | 0.777 |
| built query | 0.777 |
| HyDE, fused, question given to the reranker | 0.777 |
| raw feed | 0.175 |

Every sensible strategy converges, for the reason 6.4 already recorded: the
candidate window is wider than one agent's whole memory, so the reranker sees the
same 27 candidates however they were gathered. Only the raw feed stays broken,
because it gathers the wrong candidates in the first place. This is a limitation
of the corpus, not a finding about reranking — and another reason the golden run
needs to grow before 6.7's table is quoted as architecture guidance.

## Reranking: the largest gain, and two caveats

A cross-encoder is the first stage in the pipeline that reads the query *with*
the candidate. Everything before it compares precomputed representations: an
embedding made without seeing the query, a term count, properties of the memory.
That is why the gain is here and not in the scoring terms — and also why it
cannot replace retrieval, which is arithmetic rather than principle. Scoring one
pair costs about a millisecond, so ranking 50,000 memories per agent per round
would be a minute of CPU a turn. Recall comes from the cheap stage, precision
from the expensive one.

`ms-marco-MiniLM-L-6-v2` through fastembed rather than FlashRank: it is the model
FlashRank defaults to, already available on the onnxruntime this project depends
on, so it arrives with no new dependency. 80 MB, fetched once.

**Latency, cold cache:** p50 **27.6 ms**, p95 **31.7 ms** end to end, against a
120 ms budget for the rerank and 300 ms for retrieval overall. The rerank itself
is 24 ms of that for 30 candidates. Results are cached by
`(model, query, candidate texts in order)`, which cannot go stale because the
pair is deterministic given the model.

### Caveat 1: the P@5 exit criterion is not met

Phase 6 asks for `hybrid+rerank` to beat `cosine-only` by **10 points of P@5**.
It gains **1 point** over all probes, and is *worse* on the held-out split
(0.633 against 0.687).

The gain is real and it is in the other two metrics — nDCG +9.2 points,
Recall@10 +8.3. P@5 simply has little room on this probe set: it is normalised by
`min(5, labels)`, and most probes have one to three labelled memories that cosine
already placed in the top five. What reranking fixes is the *ordering* within
those five and what reaches the top ten at all.

Meeting the criterion as written would need probes with more labelled memories
each — a change to the measuring instrument, which must not be made in the same
breath as reporting a result against it. A test asserts the shortfall so it
cannot be quietly forgotten.

### Caveat 2: the candidate window exceeds the corpus, so the two stages collapse

`buyer_1` holds **27** retrievable memories and the candidate window is **30**.
The shortlist is therefore the entire namespace, the cheap stage is bypassed, and
`cosine+rerank` and `hybrid+rerank` come out **bit-identical** — which is how the
problem was noticed rather than merely suspected. What the rerank rows above
measure is a cross-encoder ranking a whole small corpus, not a two-stage
pipeline.

Narrowing the window below the corpus size restores the comparison, and the
candidate stage does earn its place:

| window = 12 over a corpus of 27 | P@5 | Recall@10 | nDCG@10 |
|---|---|---|---|
| `cosine + rerank` | 0.762 | 0.781 | 0.749 |
| `hybrid + rerank` | **0.771** | **0.812** | **0.761** |

Fusion feeds the cross-encoder a better twelve than dense search alone. That is
the only evidence here for the two-stage design, and it is thin — one corpus, one
window size. A larger golden run is the fix, and it is 6.7's business rather than
something to change while quoting numbers from the current one.

## Composite scoring: what each term does, and why the total still loses

Each of PRD §7.3's terms helps the probe it was designed for:

| term | probe | cosine | with the term | what it fixes |
|---|---|---|---|---|
| importance | p02 what price I may agree to | 0.242 | 0.395 | the board's ceiling is round 1, importance 10; similarity leaves it out of the top ten entirely, and recall goes from 1/3 to 2/3 |
| redundancy (MMR) | p12 switch vendors or stay | 0.125 | 0.330 | six phrasings of one vendor's price become a spread across price, alternative, constraint and peer |
| recency | p01 Beta's price now | 0.649 | — | roughly neutral: at a late round everything is old, so the term separates little |
| social | p11 which vendors firms like mine use | 0.413 | **worse** | see below |

And the total still loses to fusion alone. The mechanism is not mysterious: each
term perturbs *every* probe, including the many where fusion's ranking was
already right, and with 16 probes the damage outweighs the two rescues.

### The relevance term was silently the weakest, despite the largest weight

The first measurement of composite scoring came out at **0.584 nDCG, well below
the 0.685 baseline**. The cause is a direct consequence of 5.3's geometry
measurement: raw cosine similarity spans only **0.330** across 30 candidates,
because real `bge-small` embeddings sit in a narrow shell — unrelated sentences
at 0.49 cosine distance, nearest neighbours at 0.30. So relevance weighted 0.35
discriminated over 0.35 × 0.330 = **0.116**, while recency weighted 0.20
discriminated over its full **0.200** and importance over **0.180**. The weights
did not mean what they said.

Rescaling the candidate set's scores to span [0, 1] fixes it and recovers most of
the loss. It has a cost worth naming: relevance becomes relative to the candidate
set, so a query with no good answer still has a candidate scoring 1.0 — the `p14`
abstention problem, which was already unsolved and is not made worse.

### The social term has the wrong sign, so its weight is zero

`trust(a, actor) · graph_proximity` needs Phase 9's trust graph. Until then the
only distinction the stored data supports is first-hand against reported, and
**that prior is backwards for this world.** Almost everything that matters to a
buyer was said by somebody else: the whole price thread is the seller's
statements, the residency rule is the regulator's. Rewarding first-hand memories
promotes an agent's own trivia — a repaired air conditioner, where the team had
lunch — over a rival's price announcement.

Measured by turning the term off and changing nothing else: **+0.033 nDCG on dev,
+0.037 on test.** A term that costs accuracy is worse than a term that does
nothing, so it is weighted zero until there is a real signal behind it, and a
test asserts the cost so that raising the weight has to be a deliberate act.

This also exposed an under-specified fixture. Sixteen golden-run memories had no
`actor` recorded, which the write path never produces — it always stores the
event's actor — and that artefact was inflating the importance term's apparent
gain on `p02` from 0.153 to 0.28. Every memory now names its source.

### λ is derived, and the first derivation was wrong

The PRD suggests λ ≈ 0.25 per round: a half-life of 2.8 rounds, which is right
for Generative Agents, whose steps are minutes of a simulated day, and wrong for
a 20-round negotiation where a round-2 memory would be at half weight by round 5.

The requirement that fixes it — a round-1 memory with high importance must still
outrank a fresh mediocre one — is a claim about the relative size of two terms,
so it can be solved: the recency term must not have halved across the longest gap
a run can produce. Setting the half-life *to* 14 rounds, as the first attempt
did, makes the two terms exactly **equal** at a gap of 14, which is a tie rather
than the required win. The half-life is the run length, 20 rounds, giving
λ ≈ 0.0347, and the test asserts the property at every gap rather than asserting
the constant.

On this corpus λ barely matters either way, because the probes are asked late
when every memory is old. The derivation is still why the number is what it is.

## What the baseline already tells us

**The expected weakness is not there.** Dense retrieval was expected to fail on
exact identifiers, and the first version of the corpus appeared to confirm it —
until it became clear that `m07` was the only code-shaped string in the fixture,
so "nearest to a bare code" was trivially right and the probe tested nothing.
Adding `PR-4409`, `PR-4411`, `GST-88214` and a second certificate version made
the probe genuinely discriminating, and cosine-only **still** scores 1.00 on
both: `bge-small`'s subword tokenisation separates `4410` from `4409` perfectly
well. The assertion that it would fail has been deleted; the measurement stays.

That matters for what comes next. Keyword fusion in 6.2 may buy less on this
corpus than the roadmap anticipates, and the honest way to find out is to measure
it rather than to build it and assume the credit.

**The real weaknesses are all composite-scoring weaknesses.** The four worst
probes need, in order: diversity (`p12` returns six memories about Beta's price
to a question about whether to switch vendors), importance over age (`p02` wants
a round-1 memory with importance 10 — the board's price ceiling — which pure
similarity buries), social affinity (`p11`), and recency (`p01` returns prices
from four rounds and cannot tell which is current). Those are 6.3's five terms,
one per probe. The baseline is, in effect, an argument for building 6.3 next.

**Retrieval cannot say "I have nothing".** `p14` asks about data residency at
round 4, before any of it was known; the correct answer is silence and top-k
structurally cannot give it. This is an interface gap rather than a tuning
problem — no weighting fixes a retriever with no notion of "too far" — and it
will not improve on its own as later rows are added.

**Ranking on a random id made the table irreproducible.** RRF scores tie often —
a memory found only by the dense half at rank 3 and one found only by the keyword
half at rank 3 score identically — so the tie-break decides real orderings rather
than edge cases. The first version tie-broke on `id`, a random UUID the fixture
regenerates on every load, and one probe's nDCG moved from 0.526 to 0.351 between
two runs of an unchanged suite. Every ranking now ends on `(round DESC,
dedupe_key)`: stable because the dedupe key is derived from content, and
preferring the later round is also the better answer when two memories are
otherwise equally good. That change alone was worth +0.024 nDCG to hybrid.

**No leaks, from the start.** Every probe honours the round it was asked in. The
as-of predicate lives in the repository's query rather than in a filter applied
afterwards, so the candidate set never contains a future memory in the first
place. The roadmap calls this the subtlest bug in the project; building the
baseline without it would have meant measuring every later improvement against a
retriever that cheated.
