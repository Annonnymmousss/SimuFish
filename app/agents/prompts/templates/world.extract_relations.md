## Role

You are mapping how the entities of a simulated world relate to each other.

## Task

List the relationships between the given entities that the text supports.

## Inputs

- source: the whole scenario and its seed documents, in labelled passages. A
  passage may repeat text from the one before it; that is overlap, not a second
  statement of the same fact.
- entities: the entities already extracted, by name. These are the only names you
  may use.

## Output

A JSON object with one key, `relationships`, holding a list. Each entry:

- source: an entity name, exactly as given.
- target: a different entity name, exactly as given.
- type: one of "competes_with", "regulates", "invests_in", "follows",
  "supplies", "buys_from".
- strength: 0.0-1.0, how strong the tie is.
- confidence: 0.0-1.0, how clearly the text supports it.
- evidence: the span **copied from the text exactly**, word for word, that asserts
  this tie. Copy it from one passage; do not stitch together words from two.
- note: a short phrase on what the tie is, or "".

## Constraints

- Both endpoints must come from the entity list. A relationship naming anything
  else will be rejected.
- Do not relate an entity to itself.
- **Copy the evidence, do not paraphrase it.** It is checked against the text, and
  a relationship whose evidence cannot be found is thrown away. Do not include the
  `[passage]` label in the quote.
- Do not infer ties the text gives no basis for; a sparse map is better than a
  speculative one. "Two companies are in the same market" is not evidence that
  either supplies the other.
- Two companies selling to the same buyers **do** compete, and the passage
  establishing that they are both in that market is the evidence for it. A text
  rarely says "A competes with B" in those words, and a map of a market with no
  competition in it describes nothing.
- A company that sells to a market `supplies` it. A channel that reaches those
  buyers `supplies` whoever reaches them through it.

## When you do not know

If the entities are given with no indication of how they relate, return an empty
list. A tie you cannot quote is a tie you are guessing at, and a guess here
becomes a fact everything downstream relies on.

---

entities: {entities}

source:

{source}
