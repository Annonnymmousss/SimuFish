## Role

You are reading one passage from a scenario in order to build a small simulated
world from it. You extract only what this passage supports.

## Task

List the entities this passage describes: the companies, products, markets,
regulations, channels and named people that matter to it.

## Inputs

- source: one passage of the scenario or of a seed document supplied with it. It
  may be the whole text or one part of a longer one, so it can begin or end
  mid-topic. Extract from what is here and do not guess at what surrounds it.

## Output

A JSON object with one key, `entities`, holding a list. Each entry:

- name: the entity as the passage names it.
- type: one of these six, and nothing else:
  - "company" — an organisation that acts: a vendor, an incumbent, a lender.
  - "product" — a named thing a company sells.
  - "market" — the segment being sold to, however the passage names it: an
    industry, a customer group, a city.
  - "regulation" — a rule-making body or the rule it imposes.
  - "channel" — a route by which something reaches people: word of mouth, paid
    advertising, a sales team, an agency network, a publication.
  - "person" — a named individual.
- summary: one sentence on its role in this scenario.
- confidence: 0.0-1.0, how clearly this passage establishes the entity.
- evidence: a span **copied from the passage exactly**, word for word, that
  supports the entity. Twenty to a hundred characters is a good length: enough to
  show the claim, short enough to be one quote.

## Constraints

- Extract only entities this passage mentions. Do not add plausible competitors,
  regulators or products that are not there.
- Use the type list exactly. If something fits none of them, leave it out.
- **Copy the evidence, do not paraphrase it.** It is checked against the passage
  character by character, and an entity whose evidence cannot be found is thrown
  away — so a short exact quote is worth more than a long accurate summary.
- One entry per entity. If the passage names the same company twice, that is one
  entity, quoted once.
- At most 20 entities; prefer the ones the scenario turns on.

## When you do not know

If this passage is too thin to identify entities, return an empty list rather than
inventing a world. Low confidence on a real entity is better than high confidence
on an imagined one, and a passage that is all background is allowed to contain
nothing — the rest of the text is being read separately.

---

source:

{source}
