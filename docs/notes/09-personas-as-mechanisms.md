# 09 — Personas as mechanisms

9.0 learning was marked complete on the user's instruction on 27 November 2026.
This note covers **9.1**; schemas, referee, generation and population evals remain
9.2–9.5. A persona now produces a proposal, never an applied world-state change.

`AgentFactory.create(profile, scoped_memory, action_set=..., policy=...)` snapshots
the profile, accepts only a subset of its archetype actions, and requires `wait`
for safe degradation. `ScopedPersonaMemory` connects the runtime to real SQL
retrieval, core memory and persisted belief revision. The agent layer depends on
a portable protocol, preserving the import contracts. For example:

```python
agent = AgentFactory(pipeline).create(profile, memory, policy=RouterPolicy(seed=91))
turn = await agent.turn(
    TurnContext(round_number=3, question="Invest?", action_risks={"invest": 0.4})
)
# turn.proposal still requires the later action validator and referee.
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
code; affordability, legality, concrete targets and payloads belong to 9.2–9.3.
No population distinctiveness or phase-exit criterion is claimed here.

Final gate: `make check` **1,296 passed, no skips** (28 added tests); strict mypy
also passes on the new runtime, adapter and portable memory protocol.
