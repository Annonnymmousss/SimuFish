# Retrieval ablation

One corpus, one set of labels, one command. Every row below is produced by
`make eval-retrieval` against the golden run in
`tests/evals/cases/golden_run.yaml` and the probes in
`tests/evals/cases/retrieval_probes.yaml`.

**Status: baseline and hybrid fusion.** Rows for composite scoring, reranking
and MMR are added by 6.3–6.4 and the table is completed in 6.7.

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

| configuration | P@5 | Recall@10 | nDCG@10 | leaks |
|---|---|---|---|---|
| `cosine-only` (`retrieve_v0`) | 0.719 | 0.771 | 0.685 | 0 |
| `hybrid(RRF)` | **0.731** | **0.781** | **0.734** | 0 |

Embedder `bge-small-en-v1.5`, 384-d `halfvec`, exact scan within one agent's
namespace (5.3), 36 memories across 4 agents and 12 rounds, 16 probes, RRF k=60,
30 candidates per half.

Hybrid fusion is worth **+0.049 nDCG@10**, +0.012 P@5 and +0.010 Recall@10. The
gain is concentrated rather than broad: six probes improve, three get worse, and
seven do not move at all.

## Per-probe, nDCG@10

| probe | split | what it needs | cosine | hybrid | Δ |
|---|---|---|---|---|---|
| p03 what buyer_2 said about Gamma HR | dev | similarity | 1.000 | 1.000 | — |
| p05 `PR-4410` | dev | exact identifier | 1.000 | 1.000 | — |
| p09 `GST-88213` | test | exact identifier | 1.000 | 1.000 | — |
| p07 where vendors keep data | test | similarity | 0.951 | 0.951 | — |
| p04 when the contract ends | dev | exact fact | 0.826 | 0.826 | — |
| p14 data residency, asked at round 4 | test | **abstention** | 0.000 | 0.000 | — |
| p15 `GST-88214` | test | **near-miss identifier** | 0.631 | **1.000** | +0.369 |
| p16 `invoice PR-4411` | test | **near-miss identifier** | 0.797 | **1.000** | +0.203 |
| p06 Gamma HR's pricing | dev | similarity | 0.709 | 0.906 | +0.197 |
| p01 Beta's price now | dev | **recency** | 0.649 | 0.830 | +0.181 |
| p11 which vendors firms like mine use | test | **social affinity** | 0.413 | 0.526 | +0.113 |
| p12 switch vendors or stay | test | **diversity** | 0.125 | 0.198 | +0.073 |
| p13 Beta's price, asked at round 6 | test | as-of correctness | 0.776 | 0.815 | +0.039 |
| p08 data residency rules | test | similarity | 0.879 | 0.821 | −0.058 |
| p02 what price I may agree to | dev | **importance over age** | 0.242 | 0.121 | −0.121 |
| p10 which vendors peers use | test | similarity | 0.966 | 0.742 | −0.224 |

## What hybrid fusion bought, and what it cost

**The near-miss identifier probes are where it is unambiguously right.** `p15`
asks for `GST-88214` with `GST-88213` sitting in the corpus, and `p16` names the
invoice that is *not* the live renewal. Dense retrieval ranks the wrong one first
on both; exact matching does not, and fusion promotes it. `p15` goes from 0.631
to a perfect 1.000.

This sharpens 6.1's finding rather than contradicting it. Dense retrieval handles
an identifier fine **when the memory holding it is also the most semantically
typical of the candidates** — which is exactly the case `p05` and `p09` ask for,
and why they scored 1.00 before any keyword search existed. Ask for the near
miss and it fails. Both probes were added after this measurement, because the
original probe set could not tell the two configurations apart on the very thing
the keyword half is for.

**The cost is OR semantics.** ``websearch_to_tsquery`` ANDs its terms, so a
question passed through verbatim matches nothing at all; `keyword_query` joins
terms with `OR` instead. The price is that a query made of common words pulls in
everything containing any of them, and `ts_rank` cannot tell which of those
answers the question. That loses 0.224 nDCG on `p10` ("which payroll vendors do
firms like mine use" matches every memory containing *payroll* or *vendors*) and
0.121 on `p02`. Both are recorded as tests, so if 6.5's query construction fixes
the dilution the tests fail and have to be retired deliberately.

The honest summary of 6.2: fusion is worth about five points of nDCG here, it is
decisive on exact lookups of near-identical strings, and it actively hurts broad
queries until the query sent to the keyword half stops containing common words.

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
