# Extraction, resolution and a world worth citing
**Phase:** 4 · **Date:** 2026-10-24

## What problem does this solve?
A scenario arrives as prose. A simulation needs typed actors, the ties between
them, the constraints that bind them, and — because every finding will have to be
defended — a pointer back to the words that justify each one. Phase 4 is the
machinery that turns the first into the second without quietly inventing the
difference.

## How it works
Five stages, each of which can refuse rather than guess:

```
chunk ──Send per chunk──▶ extract ──▶ merge ──▶ relations ──▶ resolve ──▶ rules ──▶ ⏸ review
  │                          │                     │            │
paragraph-first,      quote located in       whole corpus,   normalise → block
token budget,         *that* chunk, or       both endpoints  → guard → embed
whole-sentence        the item is dropped    in view at once  → union-find
overlap
```

- **Chunking is for recall, not context.** Flash would swallow a seed document
  whole; asked for every entity in four thousand words it returns the ones at the
  edges. Paragraphs are the author's own topic boundaries, so they are free
  semantics. Offsets are absolute within the document and chunks are *sliced* from
  it, which is what lets a citation survive re-chunking.
- **Only entity extraction fans out.** An edge needs both endpoints in view at
  once, and chunking is precisely what takes them out of view, so relations and
  rules read the whole corpus. One kind of recall degrades with length, the other
  with truncation.
- **Provenance is attached, never asked for.** The model quotes; the code locates
  the quote. An item whose quote is nowhere in the text is dropped per item and
  named, because something uncitable is worse than something missing — the report
  would cite it and the citation would point nowhere.
- **Resolution is four stages, cheapest first.** Exact name folding, then blocking
  on a shared word, then two cheap guards, then one embedding comparison. Nothing
  reaches the costly step that a string comparison could have settled.
- **Worlds are insert-only.** Approval creates one; editing creates the next
  version. The table has no `updated_at`, the repository has no `update`, and
  `(scenario_id, version)` is unique, so a run that cited version 1 cannot have
  the ground moved under it.

## The code that matters
The whole resolution argument is in one precondition:

```python
def names_may_be_one_entity(left: str, right: str) -> bool:
    left_tokens, right_tokens = tokens(left, min_length=1), tokens(right, min_length=1)
    if (
        left_tokens
        and right_tokens
        and (left_tokens <= right_tokens or right_tokens <= left_tokens)
    ):
        return True
    return compact(left) == compact(right)
```

A longer name that *adds* detail to a shorter one is plausibly another mention of
the same thing; two names that each carry a word the other lacks are two things.
Embedding similarity then confirms the containment is not a coincidence. Neither
test works alone, and the measurement below is why.

## Numbers

**Resolution.** `BAAI/bge-small-en-v1.5` cosine over entity names:

| score | pair | truth |
|---|---|---|
| 0.890 | "Indian SMB market" / "Indian SMBs" | same |
| **0.779** | "labour ministry" / "finance ministry" | **different** |
| **0.773** | "labour ministry" / "Labour ministry payroll data regulation" | **same** |
| 0.720 | "market" / "Indian SMB market" | different |

A false pair scores *above* a true one, so no threshold separates them. That is
the entire reason containment is required before similarity is consulted.

**Extraction**, three hand-labelled scenarios, replayed from committed fixtures
recorded against `gemini-3.5-flash-lite`:

| | |
|---|---|
| entity identification F1 (pooled) | **1.00** (gate ≥ 0.80) |
| entity precision / recall | 1.00 / 1.00 |
| entity type accuracy | 1.00 |
| rule-kind coverage | 1.00 on all three scenarios |
| relation F1 (pooled) | **0.80** (P 0.75, R 0.86) — floored at 0.5, not gated |
| graph components across the three worlds | 7 |
| tests | 642, of which 57 are evals |

**Ablations**, entity extraction only, same sampling, each arm derived from the
production prompt with exactly one thing removed:

| arm | entity F1 | precision | note |
|---|---|---|---|
| closed type set (production) | **0.94** | 0.89 | |
| open type set | **0.67** | — | 3 of its labels fall outside the six |
| with evidence requirement | 0.94 | **0.89** | |
| without evidence requirement | 0.92 | **0.85** | recall 1.00 either way |

The control arm scores 0.94 where the full pipeline scores 1.00, and the gap is
resolution: folding the duplicate mentions that overlapping chunks produce is
worth about six points of precision on its own.

## What I got wrong first

**The eval corrected my labels more than it corrected the code.** Of the first
run's apparent failures, most were mine: I had labelled the market in one scenario
and forgotten it in two others, omitted a named product, and written an alias list
for a regulator that did not include the longer name an extractor reasonably gave
it. This is the Phase 2.5 lesson arriving again, and the useful part is that it
arrives *the same way* — as a failure that looks like the model's and is not. What
I did not do is add every entity the model produced: one of them stays unlabelled
and costs precision, because it is a facet of another channel rather than a
channel.

**Two over-merge paths, both found by tests, both of which would have deleted an
entity.** Dropping short tokens before comparing names made "Acme HR" reduce to
"Acme", which is contained in "Acme Payroll" and every other Acme-prefixed name —
the short word was the whole difference between two companies. And the exact-name
fold ran *before* the type guard, so a company and its product sharing a name
became one row. Blocking and comparing now use different token sets, and the fold
keys on type as well as name.

**A property test caught the chunker twice**, both times on inputs no fixture
would have contained. The first was arithmetic: the packing added two rounded-down
token estimates, which undercounts by up to a token per paragraph, so a chunk
built from many short ones drifted over its budget. The second was worse and only
appeared once the first was fixed — after flushing a chunk, the overlap carried
forward was appended to *without re-checking the budget*, so a wide overlap handed
the next chunk a tail that already filled it. Neither can happen at the budgets
production uses, which is exactly why generated inputs found them and examples
did not.

**A batch-level gate on evidence was the wrong shape.** One bad quote in eight
rejected the whole chunk, and the repair is a fresh generation, so the seven
entities that were already right could come back different or missing. Per-item
dropping loses only the item nobody can cite.

**Both ablations came out against the reasoning that produced them**, which is the
only reason they were worth the quota. The closed type set was argued for on query
hygiene — one concept should not appear as `regulation`, `regulator` and
`government body` at once — and that turned out to be the lesser half. The larger
effect is on identification itself: **0.94 with the list, 0.67 without**. The
sprawl shows up too, even at this size: the open arm minted `regulator` where the
closed set says `regulation`, so a filter on `type == "regulation"` would miss it
silently. And the evidence requirement, which I worried would suppress extraction,
costs **no recall at all** and buys ten points of precision — being asked to quote
makes a model check whether the text really says the thing.

Getting those two numbers honestly took one more correction. After glossing the
type list, my no-evidence arm differed from production in *two* ways rather than
one, which would have measured neither. Both arms are now derived from the
production prompt in code with exactly one thing removed.

**The measurement moved more than the thing being measured.** Three recordings of
an unchanged suite produced relation F1 of **0.83, 0.71 and 0.59**; a fourth, on a
different model, produced **0.11**. Pinning a seed did not fix it, because
sampling is only half the cause: with fourteen expected relations across three
scenarios, two different decisions by the model move F1 by more than a tenth. The
suite now measures 0.80 — the roadmap's bar — and the gate is still not set there,
because a threshold sitting exactly on the measurement flips on noise rather than
on regressions. The floor is set where it catches a collapse, and earning a real
gate means more scenarios rather than a tighter number.

**Relation extraction turned out to be a model split, not a pipeline weakness —
and then a prompt bug.** Phase 4.4 recorded, as fact, that relation extraction was
the weak link: a live build produced one relationship for seven entities. It held
for both Gemini models and not at all for `gpt-oss-20b`, which scored 0.59–0.83 on
the same code. What the eval then exposed was the actual cause, and it was mine:
the prompt said "do not infer ties the text gives no basis for", and a text almost
never says "A competes with B" in those words. Gemini obeyed; Groq inferred
anyway. Stating that two companies selling to the same buyers *do* compete — and
that the passage establishing co-presence is the evidence for it — took relation
F1 on Flash-Lite from **0.11 to 0.80**.

The same run found the entity version of the same bug. Flash-Lite was missing
every *channel* in one scenario: word of mouth, paid advertising, an agency
network, with precision 1.00 and recall 0.57. The type list named "channel" and
never said what one was. Giving each of the six types a one-line gloss took that
scenario to 1.00 — which is the ablation's own finding applied as a fix, since the
type list is the instruction that tells a model what counts as a thing.

**Choosing a model to record against took three attempts**, and each failure was
instructive. Production routes world-building to `gemini-3.8-flash`, whose free
tier allows twenty requests a day — not enough to record a suite once and retry.
Groq's `gpt-oss-20b` has the quota but is a reasoning model behind an 8,000
token-a-minute limit: it spends its output budget thinking, intermittently returns
nothing visible at all, and one such failure silently records a scenario with no
relations and then scores it. And pinning by *provider* rather than by *model*
does nothing when the task's own model already belongs to that provider — a
"google" override cheerfully kept the twenty-a-day model the policy had already
chosen.

## What I'd do differently at 10× scale
- **More scenarios before any relation gate.** The fix for a noisy instrument is
  more samples, not a looser bar: fourteen relations cannot support a threshold.
  Twenty scenarios, or three samples per scenario with the median scored.
- **Label with two people, or at least twice.** Every label correction above was
  an inconsistency between my own scenarios, which a second pass would have caught
  before the model did.
- **Measure the production model, not a stand-in.** The gate currently measures the
  model the quota allows. On a paid tier it would measure the one that ships, and
  the difference is not small — the same scenario produced one relationship on
  Flash and a connected graph on the recording model.
- **Make resolution's threshold a per-type decision.** 0.75 is one number for
  companies, markets, channels and regulations, and the measurements suggest
  regulations sit systematically closer together than companies do.
