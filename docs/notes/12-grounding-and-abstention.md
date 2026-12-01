# Grounding and abstention

## 12.0 — Learning checkpoint

The user confirmed this checkpoint complete on 2026-12-01.

A citation that exists proves that a record can be found. It does not prove the
claim follows from it. An event saying a seller changed price cannot by itself
support a claim that the price caused churn. The latter needs outcome evidence,
appropriate timing and a justified inference; a paired comparison can help but
does not automatically establish external validity or causation.

Verify the cheap properties first: namespace, ID, round, actor and visibility.
Then give a semantic Critic each surviving claim and only its cited evidence.
This bounds the Critic's input and makes deliberate false-claim probes useful.
Those verification gates belong to 12.3; a drafted paragraph is not yet a
verified report. Faithfulness asks whether claims are supported by the retrieved
context; context precision concerns the relevance and ordering of retrieved
evidence. Neither an existing ID nor relevant context alone proves support.

Abstention makes missing evidence observable: distinguish an answer that admits
insufficient evidence from an invented explanation, and test answerable and
unanswerable questions separately. Otherwise a system that refuses everything
could look safe while providing no useful answers. Unknown private messages must
remain unknown to agents who never received them. The privileged run Analyst is
allowed to inspect the trace; it is not the agent-interrogation interface.

## 12.1 — Evidence tools and parallel drafts

`AnalystService(runs).draft(run_id)` dispatches one LangGraph `Send` branch per
section, with at most three branches active concurrently. Each branch chooses a
read tool using the existing structured-output runner and task `report` through
the application's pipeline. Its next decision sees previous tool results, not a
dump of the entire simulation. The service returns six ordered **unverified**
draft sections and their evidence transcripts. Optional section selection is
validated for known, unique names. No new dependency or model routing is needed.

The caller selects the run, observed horizon and optional calibrated comparison;
the model cannot select another run or change the horizon. Tools are:

| Tool | Evidence and limits |
|---|---|
| `query_events` | Committed resolution events, with actor, summary substring, visibility and round filters. |
| `get_metric_series` | Decimal strings from the existing per-round metric vector. Unknown or absent coordinates return `metric_not_observed`, never invented zeros. |
| `get_agent_actions` | Recorded proposals, acceptance and actual event IDs for one known actor. |
| `search_memories` | Literal, case-insensitive substring search of one agent's memories in one run. Creation round and validity intervals apply before pagination. SQL wildcard characters are escaped. No embedding or provider call, access increment or salience mutation. |
| `get_divergence` | The existing independently calibrated comparison, with its validity caveat and paginated onset-event evidence from both conditions. An unrelated comparison is rejected. Historical horizons cannot expose a later full-cohort result. |

Round receipts are copied once per analysis. Memory searches use independent
sessions with explicit time bounds; this is not a database-wide repeatable-read
snapshot of a concurrently changing run. Missing memories or empty pages do not
prove that nothing happened. The current internal service is privileged; exposing
it to end users still requires the later API/UI work and appropriate authorization.

Each section defaults to four tool calls and at most five model requests,
including the final drafting opportunity; there are no hidden repair calls.
Validated configuration allows 1–10 tool calls and 600–4096 output tokens per
request (default 1600). Tool errors consume a call. A model requesting another
tool after exhaustion receives no additional evidence or model retry. Malformed,
truncated and provider-failed sections retain an explicit status and abstaining
text; cache misses propagate so missing recordings cannot masquerade as success.

Each page has at most 50 rows and a 16,000-character row-content budget, with a
next offset and explicit truncation. Oversized individual records produce an
explicit error instead of being silently clipped into misleading evidence.
Transcripts and drafted prose remain bounded by the section budget. `Send`
branches have local transcripts and counters; deferred fan-in assembles the
requested order after every branch finishes.

The prompt treats event summaries, action reasons and memories as untrusted data
and asks for actual run/event IDs and explicit uncertainty. This instruction does
not establish semantic correctness. The structured claim contract, renderer,
programmatic citation validation, Critic, interrogation and live groundedness
evals remain 12.2–12.5.

Verification covers controlled model replies through the actual graph, concurrent
fan-out, independent tool budgets, malformed/truncated replies, cache misses and
invalid requests. Real Postgres tests run managed simulations, check actual
event/action/metric receipts and pagination, search unembedded memories with
literal wildcard characters, reject future/foreign memory data, and inspect a
real calibrated price intervention with both-sided onset witnesses. These are
mechanism checks with controlled decisions, not a live-model grounding score.

Gate on 2026-12-01: `make check` **1,812 passed, no skips**, including 24 new
Analyst tests; lint, ordinary/strict mypy and all import contracts pass. The
database started for verification is stopped afterward. Next checkpoint: 12.2.
