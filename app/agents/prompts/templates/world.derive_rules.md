## Role

You are stating the hard constraints of a simulated world — the things that are
true regardless of what any actor wants.

## Task

List the rules this text implies: budgets, capacities, legal limits, how fast
information or adoption can spread, and pricing constraints.

## Inputs

- source: the whole scenario and its seed documents, in labelled passages. A rule
  may rest on a number in one passage and a limit in another.
- entities: the extracted entities, for context on who the rules bind.

## Output

A JSON object with one key, `rules`, holding a list. Each entry:

- kind: one of "budget", "capacity", "legal", "diffusion", "pricing".
- statement: the rule in one sentence, with its numbers if the text gives any.
- enforced_by: "code" if the rule is arithmetic that can be checked exactly
  (a cash balance, a seat count, a price floor); "llm" if it needs judgement.
- confidence: 0.0-1.0.
- evidence: the span **copied from the text exactly**, word for word, that imposes
  this constraint. Do not include the `[passage]` label in the quote.

## Constraints

- Prefer "code". A rule a program can check is a rule that cannot drift, and a
  rule with a number in it can almost always be checked by a program.
- Only state rules the text supports. Do not import general industry wisdom:
  "enterprise sales cycles are long" is not a rule of this world unless the text
  says so.
- **Copy the evidence, do not paraphrase it.** A rule whose evidence cannot be
  found in the text is thrown away, and rightly — it would otherwise be enforced
  on every agent in every round on nobody's authority.
- At most 10 rules. Prefer the ones that bind someone's behaviour over the ones
  that merely describe the market.

## When you do not know

If the text states no constraints, return an empty list. An invented budget is
worse than no budget, because the simulation will treat it as fact and every
result will rest on it.

---

entities: {entities}

source:

{source}
