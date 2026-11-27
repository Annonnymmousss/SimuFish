# 09 — Personas as mechanisms

9.0 learning was marked complete on the user's instruction on 27 November 2026.
This note covers **9.1–9.4**; population action evals remain 9.5.
A persona proposes; the code referee applies accepted actions.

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


## 9.3 — A referee transaction, not another model decision

`RefereeService.initialize(RefereeConfig(...))` freezes the run seed, approved
world, entity ownership, base cost terms, initial stock/prices and rule bindings.
Each `RuleBinding` identifies the exact reviewed WorldRule by a content hash and
supplies a typed program: `BudgetRule`, `CapacityRule`, `LegalRule`,
`DiffusionRule` or `PricingRule`. These are explicit code-owned parameters, not
numbers guessed from prose. Missing code bindings or wrong kind/hash fail
initialization. Unassessed rules, including those marked `llm`, reject non-wait
actions. Typed binding accuracy remains a configuration-review responsibility;
the engine does not claim to translate arbitrary English rules.

`admission(run_id, actor)` supplies current scoped balances, prices, feed and a
legal-checker view for the 9.1 persona. `resolve(RoundRequest(...))` then takes a
Postgres `FOR UPDATE` lock on the run and rechecks the whole batch against current
state. Migration 0017 stores balance rows, round receipts and before/after/delta
audit entries. All effects and receipt/event JSON commit atomically. A failed
transaction changes none of them; an exact replay returns its stored receipt,
even after a service/pool restart. Reordered inputs are the same batch; changed
committed decisions raise `RoundConflict`. Receipt snapshots are historical;
`state(run_id)` reads current state. The scheduler/batch producer remains Phase 10.

The code resource vocabulary now includes `inventory` and `credibility` alongside
`budget` (cash), `attention` and `headcount`. Decimal balances stay nonnegative;
credibility stays within [0,1], and stock/workforce are integral. Inventory must
equal the sum of named holdings. Purchases transfer current-price cash and stock;
churn returns units with no invented refund. Investments credit the declared
company owner; fines debit the owner's cash and credit the regulator only if the
whole transfer is possible. Hiring adds staff, poaching moves them, and only the
owner can change prices or launch a product/feature. Initial stock, ownership,
prices and active products must be supplied explicitly. There is no automatic
production, market demand, bankruptcy, debt or hidden credit facility.

Base fixed/per-unit terms are overhead. Buy costs add the authoritative market
price, investment adds its amount, and campaign adds its spend. Counterparty fine
payments count toward gross cash outflow bounds too; credits cannot hide a fee.
Attention, credibility, overhead cash and campaign spend are explicitly consumed.
Inventory expenses require whole units of the named holding. Capacity limits
count buy quantity, hire/poach count, and one unit for other selected actions.
Diffusion caps check the actual event audience (including the actor) and accepted
public-event count; an oversized broadcast rejects instead of silently inventing
recipients. Pricing constraints cover both updates and executed purchase quotes.

The fixed priority is fines, price changes, other actions, then wait. Within a
priority, SHA-256(seed, round, actor) chooses order. Input order, private wording
and run UUID cannot influence the tie-break. Sequential checking makes stock and
capacity collisions reproducible, and rejected actors pay no cost. The round's
visible-event set is frozen before resolution, so an agent cannot reference an
event another action has yet to create. Outcome events preserve DM/private
visibility; public payloads omit deliberation reasons, memory citations and
balance snapshots. Complete receipts/audit entries are privileged operator data,
not an agent feed. Feed delivery and timeline rendering remain Phases 10 and 13.

The optional `narrate(pipeline, run_id=..., event=...)` receives an already resolved
event and returns separate prose. It runs outside the transaction, uses a capped
structured call, and rejects digits. Its output cannot replace the authoritative
summary, resource values or events. Missing recordings raise in evals; provider
failure falls back without affecting an already committed outcome. One live Groq
recording verifies this path, with the same recording replayed offline.

Verification includes all 30 action paths, bounds for all five rule kinds,
current-price checks, ownership, cash/stock conservation, seeded conflict winners,
privacy and snapshot isolation. A Hypothesis run generated **1,000 passing cases,
zero invalid/failing cases**, exercising 3,000 submitted buy/invest actions with
varied budgets, stock, seed and legal limits. No rejected action gets transfers
or audit debits. This supports the illegal/unaffordable-application checkpoint;
it is not a population distinctiveness or adherence result. Real Postgres tests
exercise concurrent retries and conflicting batches, restart replay, crash
rollback after writes, cross-run isolation and server-side numeric constraints.

What changed during verification: Postgres rejects infinity through numeric
field overflow rather than the check-constraint exception used for negatives and
NaN. Tests now check the server SQLSTATE instead of assuming one driver subclass.
Read-only admission/state views take the same short run lock to avoid mixing old
position JSON with newly committed balance rows under READ COMMITTED.


9.3 gate: **`make check`: 1,438 passed, no skips** (72 added tests), all import
contracts kept and strict mypy green on the changed domain/service/repository/
narration modules. The live narration used 393 input/145 output tokens,
1,019.09 ms, $0.000072975 notional cost; offline replay and scoped trace attribution
pass. Migration 0017 was applied locally; the database was stopped after checks.
Nothing was committed. Next: 9.4 persona generation, diversity and approval.


### 9.4 — Generated populations, reviewed before use

New builds insert a deterministic `generate_personas` node between rule derivation
and the existing approval interrupt. Templates cycle through all eight archetypes;
count defaults to 16 (8–64 supported). A local seeded RNG samples declared uniform
priors: mechanism traits mostly [0.05,0.95], customer price sensitivity [0.4,0.95],
other price sensitivity [0.05,0.95], and temperature [0.1,0.4]. Resources are
synthetic assumptions (cash 1000, attention 20, headcount 1, inventory 0,
credibility 0.5); they are editable rather than asserted facts about the scenario.

Screening requires variance ≥0.01 on four of risk tolerance, skepticism, herd bias,
patience and verbosity, plus different people retaining the declared minimize/maximize
market-price objectives. Custom goal prose is preserved but is not semantic proof
of conflict. Failed draws resample using the same local RNG, at most five times;
exhaustion rejects. A narrowed-prior fixture actually fails its first draw and
passes its second. A collapsed-prior fixture exhausts its three-draw test budget.
This structural screen does not establish distinct action distributions.

Trust initialization needs explicit `{persona_id: canonical_entity_name}` bindings
in the optional build request. A follows edge initializes the source persona's
trust in the target at its strength. No reverse edge or identity is invented;
unbound pairs stay neutral at 0.5, and self trust is omitted. Bindings and seed
remain in the checkpoint/API. Trust is a reviewed initial snapshot, not a live
subscription to later graph edits; the reviewer can edit it directly.

The shared draft/world editor now exposes persona fields. The existing Phase-3
interrupt names persona keys; atomic review merging validates archetype actions,
roster trust, numeric resources and diversity before applying any edit. Refused
approvals stay suspended with reasons and an audit entry. Approved profiles enter
immutable World versions, and revising a profile creates a new version. Real
Postgres tests recreate the build service before editing/resuming and prove no
regeneration or provider work occurs. Existing pre-9.4 checkpoints without a
roster remain readable; new builds generate profiles automatically.

What changed during verification: archetype action sets are frozensets. Sorting
them before serialization avoids process-hash-dependent profile order despite a
fixed RNG seed. Generator trust deliberately remains neutral without explicit
world identities; guessing identity from a role would fabricate social evidence.
Phase 4's deferred generated/editable-roster criterion is now covered. 9.5 still
needs adherence, action clustering, reflection effects and conservatism measurements.

9.4 gate: **1,457 passed, no skips** (19 new tests), all import contracts kept,
strict mypy on every changed Python module/test, and frontend lint/typecheck pass.
A synthetic browser preview verifies editing and returning to review (round 2),
and the styled Turbopack development layout was inspected. Webpack production
compilation passes; the normal Turbopack production build is environment-blocked
by worker port binding, so it is not claimed as verified. Generation adds no
provider calls and needs no migration. No commit was created.

## 9.5 progress — evaluation infrastructure and a packing defect

9.5 remains **in progress**. The population experiment has processed 35/100 main cases (34 model/repair
responses and one unusable completion);
there is no completed population adherence score, reflection-effect measurement,
clustering result or five-round trait smoke. Run `make eval-personas` for strict
replay, or explicitly use `make eval-personas ARGS='--mode cache_first'` to resume
recording after provider quota recovers. Individual stages accept `--stage`;
`--stage calibration` evaluates only the judge's constructed controls.

The fixed pilot uses ten seeded profiles across eight archetypes, five matched
market cases, budget 120 and two synthetic trusted source actors per persona.
The main comparison changes source-aware packing only; the persona prompt, facts,
traits and seed stay fixed. A separate five-case influencer ablation compares the
optional decision-framing prompt, with identical source-aware packing in both arms.
The default persona prompt is unchanged. Framing makes the cost of deferring and
the rating scale explicit, while retaining justified waits and negative decisions.
It has not yet been evaluated; scarce resources and expiring opportunities are
held fixed rather than presented as separately identified interventions.

The pilot exposed a code defect before a prompt-level bias could be measured:
packing deduplicated normalized text even when it came from two different trusted
actors. Skeptical personas require two credible sources; their own packing step
removed the corroboration they needed. Persona consumers now preserve equal text
with different known actor provenance. Repeated copies from one/unknown actor and
identical nonempty source-event sets still collapse. Source labels count toward
the same hard context budget, and memories remain whole. Other consumers retain
the original text-only default. Declared provenance is not proof that real-world
sources are independent; the experiment supplies that provenance explicitly.

One recorded, strictly replayed corroboration probe gives this before/after:

| Same influencer and verified growth case | Text-only packing | Source-aware packing |
|---|---|---|
| Credible packed actors / required | 1 / 2 | 2 / 2 |
| Action | wait | review, rating 5/5 |
| Resolved citations on the review | — | 2 |

This is a mechanism regression, **not** a population mitigation estimate.
The artifact is `docs/results/persona-packing-probe.json`. Trust cutoffs and code
admission still apply; retaining an untrusted second source does not satisfy the
two-source requirement.

The current Gemini judge prompt passes ten constructed positive/negative controls
in both presentation orders: accuracy 20/20 and order consistency 10/10. Controls
include a prompt-injection attempt and all carry the same admitted status, so the
judge cannot obtain its labels from a validation flag. This is a constructed
calibration, not independent human agreement or a population adherence result.
The declared different-family policy remains Groq-hosted `openai/gpt-oss-20b` for
persona turns and Google `gemini-3.5-flash-lite` for reflection/judging.

The larger run stopped at Groq's **tokens-per-day** allowance. A one-attempt
provider diagnosis reported limit 200,000, used 199,032 and requested 1,489 tokens.
It was not a requests-per-minute problem. Explicit daily quota errors now map to
`DailyQuotaExhaustedError`, avoiding pointless same-model retries. The benchmark
stops on transport/quota/circuit failures and records their history separately;
it never fills the remaining population with safe waits and calls that behavior.
One first-attempt empty completion remains an immutable outcome-only record,
distinct from a cacheable model response. Source-aware successful responses and
previous valid baseline responses replay without keys or a provider client.

The JSON manifest freezes profiles, cases, models, prompts and packing version.
Reflection plans checkpoint before dependent persona calls, and core comparisons
include an unchanged-core repeat at another seed. Those comparisons use controlled
retrieval and bounded in-memory core blocks; they do not claim new SQL persistence
or Phase 10 scheduler coverage. The existing scoped-tool/SQL tests still exercise
actual persisted core edits.

The analysis code reports model responses separately from fallbacks, counts actual
packed source shortfalls, and excludes provider failures from action distributions.
It reports native-action and shared-intent clustering because different roles
have different permitted actions. Matched permutation tests hold scenario fixed,
use exact small-design enumeration, and apply Holm correction to the 45 persona
pairs. A significant omnibus result would not establish all 45 pairwise differences.
**Five cases cannot meet that pairwise exit criterion:** even complete separation
has minimum two-sided exact p = 2/32 = .0625 before correction. This pilot must be
expanded into a sufficiently powered confirmatory design before that roadmap exit
can be ticked. No statistical threshold has been relaxed to fit observed results.

The saved discovery and outage JSON files are explicitly invalidated experimental
attempts, retained for audit. Across all successful cached requests in this new
fixture namespace, including discarded exploratory prompts and repairs, there are
80 Groq responses / 172,903 tokens ($0.02578485 notional) and four Gemini responses /
12,365 tokens ($0.00889490 notional). These totals exclude uncached failures and
standalone diagnostics; they are registry-price estimates, not a billing invoice.
Replaying the recordings adds zero billable usage.

9.5 progress gate: `make check` **1,501 passed, no skips**. Strict mypy also
passes on the changed runtime, provider adapter, runner and evaluation helpers.
This verifies the implementation and available recordings; it does not complete
the unfinished live population experiment.
