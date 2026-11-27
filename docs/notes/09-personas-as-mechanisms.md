# 09 — Personas as mechanisms

9.0 learning was marked complete on the user's instruction on 27 November 2026.
This note covers **9.1–9.2**; referee, generation and population evals remain
9.3–9.5. A persona now produces a proposal, never an applied world-state change.

`AgentFactory.create(profile, scoped_memory, action_set=..., policy=...)` snapshots
the profile, accepts only a subset of its archetype actions, and requires `wait`
for safe degradation. `ScopedPersonaMemory` connects the runtime to real SQL
retrieval, core memory and persisted belief revision. The agent layer depends on
a portable protocol, preserving the import contracts. For example:

```python
agent = AgentFactory(pipeline).create(profile, memory, policy=RouterPolicy(seed=91))
turn = await agent.turn(
    TurnContext(round_number=3, question="Invest?", action_risks={"invest": 0.4}, validation=state)
)
# state is the current ActionContext; turn.proposal still requires referee resolution.
```

| Trait | Code mechanism (traits are fractions from 0 to 1) |
|---|---|
| skepticism | Existing revision α falls linearly from .30 to .08; credibility cutoff rises from .20 to .80; at ≥.75, non-wait actions need two distinct source actors instead of one. |
| risk_tolerance | Caller-assessed action risk must be ≤ tolerance; unspecified risk excludes the action. `wait` is always risk zero. |
| herd_bias | Retrieval social weight = .30 × trait, using the profile's trust table. Other weights remain Phase 6's tuned .65/.108/.108/.054 for relevance/recency/importance/redundancy. |
| patience | Cadence = 1 + floor(4 × trait) rounds: 1–5. Early/duplicate calls return `not_due` without memory or model work. |
| verbosity | Content cap = 80 + floor(400 × trait) characters; requested output budget = 1024 + floor(1024 × trait), bounded by router policy. |
| temperature | Requested temperature is capped by policy (maximum .40); the provider adapter still drops unsupported sampling parameters. |

Missing behavioral traits default to .5, except temperature=.2. `trend_following`
is retained as the legacy fallback for absent `herd_bias`; explicit `herd_bias`
wins. The new trait names extend the existing closed schema without migrating
stored profiles. Frontend traits remain an existing string-to-number mapping.

The three skepticism mechanisms answer 9.0's question: **slower confidence
movement, a higher evidence cutoff, and more independent corroboration**. The
cutoff uses importance/10 × trust(source), with unknown sources=.5 and self=1.
Only credible **packed** evidence feeds revision or can be cited for action;
unknown sources count together, and repeated citations cannot manufacture
independence. Initial beliefs and core instructions are not corroborating sources.
Importance is an existing salience proxy, not a calibrated probability of truth.
These policy constants need later sensitivity/adherence evaluation.

Capping actions per archetype prevents invented capabilities and reduces the
choice space. The factory cannot expand a profile's capabilities; structured
validation also checks the risk-filtered choices. Invalid output gets at most
two repairs then `wait`. Proposal-provider failure and truncated responses produce explicit
safe waits; replay misses still raise. Returned citation IDs resolve only to
supplied memories. Scope, recorded round, validity interval and core-memory round
are checked before prompting; a current core block cannot impersonate historical
state. Latest belief revisions likewise cannot be used for older turns. Context packing uses the existing 900 estimated-token cap. The seed hashes
run seed, run scope and round; it is reproducible, not a determinism guarantee for
remote providers. Calls carry run/agent/round and prompt-version attribution
through LLMPipeline's existing ledger and tracing hooks. A captured OTel trace
verifies this attribution; external tracing backends are disabled in this setup.

**Evidence.** Controlled scripts across twenty evenly spaced risk levels yield
4/20 investments at tolerance=.2 and 16/20 at .8, changing only that trait.
This measures the gate, not statistical diversity among live personas. Real
Postgres tests verify differing persisted belief deltas, core-memory inclusion,
foreign/future exclusion and a social-weight ranking change. One live Groq
persona-turn call returned a valid cited investment on its first attempt:
695 input + 716 output tokens, 1423 ms, $0.000266925 notional cost. The recording
replays without provider credentials. No judge or additional provider is needed.

**What I got wrong.** The roadmap example inverted risk tolerance; higher
tolerance now permits higher risk. A first retrieval test also assumed social
weight must beat relevance with only two candidates: normalized relevance can
span .65, exceeding the .30 social cap. Five nearby candidates demonstrate the
intended reranking without inflating social influence. This is a behavioral
control, not a claim that social weighting improves retrieval accuracy.

Cadence is instance-local and serialized by a lock; durable scheduler state,
restarts and fairness are Phase 10. Risk assessments come from trusted caller
code; 9.2 validates affordability, legal assessments and concrete targets; 9.3 applies effects.
No population distinctiveness or phase-exit criterion is claimed here.

9.1 gate: `make check` **1,296 passed, no skips** (28 added tests); strict mypy
also passes on the new runtime, adapter and portable memory protocol.


## 9.2 — Payloads before effects

The old generic envelope could express “invest” without naming a company or an
amount. It now uses 30 Pydantic models, including `wait`, with an `action` tag and
one union per archetype. `Invest` requires an entity target and positive amount;
`Buy` requires quantity; `Hire`/`Poach` require count; `PriceChange` requires a
new price; `Campaign` requires spend; `Review` requires a 1–5 rating; messages
require content. Fixed target kinds are agent/entity/event, with canonical IDs
checked against the world's finite roster, entities or visible feed. No target
is invented by accepting a free-form ID. Counts are strict positive integers,
money is finite, bounded Decimal with at most two fractional digits, and unknown
fields are rejected. Single-value tags are shown explicitly in prompt examples.

Every `TurnContext` now requires an `ActionContext` with matching run/agent/round,
approved world, current balances, cost terms and feed. This state comes from
trusted caller code, never the model. The checks are ordered: action set,
affordability, legal rules, then target existence/type/visibility. Quotes explicitly
state fixed and per-unit costs (buy quantity, hire/poach count); investment amount
and campaign spend are added as cash costs. A fine is the target's eventual
liability, not a regulator expense. Missing quotes reject even apparently free
actions. Acceptance compares to a snapshot; it neither reserves nor spends it.
The 9.3 referee must recheck balances atomically before applying effects.

A `LegalChecker` capability supplies code verdicts for the world's legal rules.
Absent or unsupported assessments reject, including rules marked `llm`; matching
prose keywords never grants permission. This is the admission interface; 9.3
implements rule interpretation/resolution for all code-enforced rule kinds.
`wait` remains a safe internal no-op. Hidden and future event targets receive a
generic absent-target reason; private events cannot be amplified publicly.

Structured repairs preserve a private `rejected_action` Event for each failed
attempt, including schema errors, illegal/unaffordable payloads, unknown targets,
trait-gate failures and truncation. It includes stage, code, bounded reason,
attempt and typed attempted payload when parsable. Invalid raw text is hashed,
not copied into the audit body. Events keep stable IDs on replay, use the normal
Event JSON shape, and never broadcast private attempted content. `PersonaTurn`
returns them in `rejections`; the existing memory writer can consume them today.
Phase 10 connects delivery to the run loop; Phase 13 renders the run timeline.

Verification covers every action variant and each archetype union; a 1,000-case
property check admits no investment beyond its snapshot budget. Real Postgres
stores a rejection exactly once across replay and only for its actor. The final
live Groq check returned a valid cited investment for 100.00 on its first attempt
(816 input/377 output tokens, 1,097.79 ms), then replayed offline. Two live checks
cost $0.00038985 notional in total; no judge/provider-policy change was needed.

What needed correction: generic schema formatting renders single-value Literals
as strings, so action contracts now print literal tags and the empty wait payload
explicitly. This correction is local to action contracts, keeping existing agents'
recordings valid. Neither admission nor these tests claim the Phase 9 exit
criterion that illegal actions are never *applied*; execution is still 9.3.


9.2 gate: `make check` **1,366 passed, no skips** (70 added tests). Strict mypy
passes on changed domain/action/runtime/structured modules. The database was
stopped after verification; no commit was created. Next: 9.3 referee resolution.
