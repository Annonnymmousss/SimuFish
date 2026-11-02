# Retrieval ablation

One corpus, one set of labels, one command. Every row below is produced by
`make eval-retrieval` against the golden run in
`tests/evals/cases/golden_run.yaml` and the probes in
`tests/evals/cases/retrieval_probes.yaml`.

**Status: baseline only.** 6.1 establishes the row everything else is measured
against. Rows for hybrid fusion, composite scoring, reranking and MMR are added
by 6.2–6.4 and the table is completed in 6.7.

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
| `cosine-only` (`retrieve_v0`) | 0.68 | 0.74 | 0.68 | 0 |

Embedder `bge-small-en-v1.5`, 384-d `halfvec`, exact scan within one agent's
namespace (5.3), 36 memories across 4 agents and 12 rounds.

## Per-probe, for the baseline

| probe | split | what it needs | nDCG@10 |
|---|---|---|---|
| p03 what buyer_2 said about Gamma HR | dev | similarity | 1.00 |
| p05 `PR-4410` | dev | exact identifier | 1.00 |
| p09 `GST-88213` | test | exact identifier | 1.00 |
| p10 which vendors peers use | test | similarity | 0.97 |
| p07 where vendors keep data | test | similarity | 0.95 |
| p08 data residency rules | test | similarity | 0.88 |
| p04 when the contract ends | dev | exact fact | 0.83 |
| p13 Beta's price, asked at round 6 | test | as-of correctness | 0.78 |
| p06 Gamma HR's pricing | dev | similarity | 0.71 |
| p01 Beta's price now | dev | **recency** | 0.65 |
| p11 which vendors firms like mine use | test | **social affinity** | 0.41 |
| p02 what price I may agree to | dev | **importance over age** | 0.24 |
| p12 switch vendors or stay | test | **diversity** | 0.13 |
| p14 data residency, asked at round 4 | test | **abstention** | 0.00 |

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

**No leaks, from the start.** Every probe honours the round it was asked in. The
as-of predicate lives in the repository's query rather than in a filter applied
afterwards, so the candidate set never contains a future memory in the first
place. The roadmap calls this the subtlest bug in the project; building the
baseline without it would have meant measuring every later improvement against a
retriever that cheated.
