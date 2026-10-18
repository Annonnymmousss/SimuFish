# One agent, done properly
**Phase:** 2 · **Date:** 2026-10-18

## What problem does this solve?
A model that returns prose where a schema was asked for must not be able to stop a
20-round simulation with 16 agents in it. Phase 2 is the machinery that makes a
single agent *dependable*: a prompt that is a versioned file with a contract, an
output shape tight enough to repair against, tools that cannot raise or double-write,
middleware that keeps secrets out of our own storage, and an eval that says whether
any of it actually works.

## How it works
Five layers, each with one job:

```
prompt (file + contract)  →  structured call (3 gates)  →  tools (4 guarantees)
                             ↑                             ↑
                   middleware (scrub/trim/guard)      idempotency log
                             ↓
                        eval harness (deterministic + judged)
```

- **Prompts are files** whose *content hash is the version*; that version reaches
  the trace, the ledger row and the response-cache key, so editing a prompt
  invalidates its recordings rather than silently replaying the old wording. Agent
  prompts must declare Role, Task, Inputs, Output, Constraints and *When you do not
  know* — each with a body, with every `{variable}` explained. A CI test enforces it.
- **Three gates**: schema parse (with a bounded repair loop that shows the model its
  own output and the exact errors), semantic checks the schema cannot express
  (is this action legal *this turn*, do these ids exist), then a degraded fallback
  so one bad generation costs a dull turn instead of the run.
- **Tools** never raise, validate arguments before running, cost a per-turn budget,
  and commit a mutating write together with its idempotency record in one
  transaction — so neither a crash nor a concurrent duplicate can write twice.
- **Middleware** shapes the request before it leaves the process. It is the app's
  only LLM handle, because an opt-in protection is not a protection.

## The code that matters
The whole of Phase 2 hangs on being able to say *precisely* what was wrong:

```python
def _validate[T: BaseModel](text, output, checks) -> T | list[str]:
    try:
        value = output.model_validate_json(extract_json(text))  # gate 1
    except ValidationError as error:
        return [f"{'.'.join(map(str, e['loc'])) or 'body'}: {e['msg']}" for e in error.errors(...)]
    if problems := [m for check in checks for m in check(value)]:  # gate 2
        return problems
    return value
```

A list means "repair with these words"; a value means "done". The repair prompt is
a template, not an f-string, so it is versioned like everything else.

## Numbers
From `make eval-agent`, replaying committed fixtures (zero provider calls):

| | |
|---|---|
| structured first-pass rate | **1.00** (target ≥ 0.90) |
| cases / judged sound rate | 15 / 1.00 |
| judge κ vs my labels | **0.67** (target ≥ 0.60), 85% raw agreement |
| tokens for a full eval run | 9,999 (~$0.0002 notional, $0 actual) |
| tests | 367, of which 38 are evals |

## What I got wrong first
**The eval's first live run found a bug in my own prompt.** First-pass rate came
back **0.73**, and every failure was the same: `score / confidence / reason: Field
required`. The fixtures showed why — the model was answering with the *JSON Schema*:

```json
{"description": "Tight on purpose: every constraint here is one the repair loop can quote.",
 "properties": {"score": {...}}, "required": [...]}
```

Two defects in one line of mine. Dumping `model_json_schema()` into the prompt
invites a schema-shaped reply, and it leaked my **class docstring** — written for
developers — into the model's instructions. Replacing it with an instance-shaped
contract (`"score": integer (1..10)`) took first-pass from 0.73 to 1.00, and cost
fewer tokens than the schema did.

**Then the eval found three bugs in my assertions, not the agent's behaviour.**
- `must_mention` keyword lists failed on *good* answers: "thought-leadership
  brand", "coverage priorities", "audit risk" are all real stakes my lists did not
  contain. After the third widening I accepted the check was testing my vocabulary
  and deleted it. Stake quality is the judge's job; "is this sentence an echo of the
  event?" is measurable, so that is what the deterministic layer now asserts.
- `expect_low_confidence` on abstention cases was wrong in one case and arguable in
  the other: being sure a football transfer is irrelevant to a regulator *is* being
  sure. The eval now asserts the behaviour that matters downstream — the agent says
  it cannot judge — rather than a self-reported number.
- One band ([6,10]) was over-precise: the model's 5, with sound reasoning, was
  defensible. Widened to [5,10], which still catches a scorer treating compliance
  as noise.

The pattern worth keeping: when an eval fails, the first question is whether the
*assertion* encodes something I actually believe.

## What I'd do differently at 10× scale
- Judge with a panel, not one call. κ 0.67 is "good enough to gate on" but a single
  judge on 20 labels is a thin instrument; Phase 8 should use 3 lenses and majority.
- Move fixtures to content-addressed storage and prune by last-hit; 50 files is fine,
  5,000 would make the diff unreadable.
- Measure provider-native structured output against prompt-and-parse now that the
  harness exists — if native enforcement also gets 1.00, the repair loop becomes a
  safety net rather than a working part, which is a better place for it to be.
