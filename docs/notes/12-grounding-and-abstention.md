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

## 12.2 — Report contract and citation targets

`AnalystService.report(run_id)` returns `AnalystReport` format version `1` with
all six PRD sections in canonical order. `draft` still supports the earlier prose
interface. Structured sections use the same independent tool/model budgets and
`Send` fan-out, with no additional synthesis call. Each claim has text, one to ten
distinct event IDs, finite confidence in [0, 1], a fact/inference/speculation kind,
round and optional actor ID. Sections allow up to eight claims. A section without
claims must explicitly abstain; failed or exhausted sections retain their status
and an abstention rather than inventing a claim to satisfy the schema.

The report itself always says `verified: false`, `groundedness_score: null` and
includes the simulation validity caveat. Confidence is a model estimate, not a
groundedness score. The contract does not establish semantic support or enforce
actor/round/counterfactual consistency; those checks and Critic policy are 12.3.

`POST /api/v1/runs/{run_id}/report` accepts an object with optional `as_of_round`,
`budget`, and paired `comparison_group_id`/`calibration_group_id`. Generation uses
the application's LLM pipeline and may consume provider quota; `{}` requests the
default six-section report. It returns `{report, markdown}`. Reports are returned
to the caller; persisted verified reports are later work. OpenAPI publishes the
complete nested schema and generated frontend types derive from it.

Citation provenance comes from observed event/action tool rows and both-sided
divergence witnesses, retaining their actual run IDs. It does not come from model
URLs. The Markdown renderer links a citation only when that event ID has one
unambiguous observed source; unresolved and ambiguous IDs remain visible without
a link. They are not silently dropped or treated as supported. Memory IDs cannot
stand in for event IDs: the Analyst must query the underlying events.

The renderer emits the six headings, kind/confidence/round labels and evidence
limits, with a visible unverified-draft warning. Model text is literal text:
HTML, Markdown links, heading syntax and line breaks cannot introduce executable
markup or substitute a citation destination. Citation IDs are encoded as query
parameters, avoiding path-segment ambiguity even for punctuation or dot segments.

A link targets `/runs/{run_id}/events?event_id=...`. This small citation page uses
`GET /api/v1/runs/{run_id}/event?event_id=...` to display the actual committed
event's ID, actor, round, visibility, summary and payload. A missing or foreign
event returns 404, and UI loading/error states remain explicit. It is a privileged
run inspector, not per-agent interrogation. The full report page/Markdown viewer
and scrolling a timeline to a selected event remain Phase 13; this checkpoint
provides real citation destinations without claiming the timeline exit is done.

The real-record integration probe found that template rendering collapsed `}}`
inside nested JSON tool results. The Analyst now quotes data and output-example
braces before the registry's existing unescape step, preserving nested objects
and literal braces
without changing unrelated prompt bytes or invalidating other replay fixtures.

Checks cover JSON round-trips, missing/duplicate sections, empty claims versus
abstentions, confidence bounds, semantic-kind labels, malicious markup, encoded
citation IDs, unresolved/ambiguous sources, nested evidence transport and mode
validation. Real Postgres checks generate six sections through the actual graph,
resolve exact committed events, reject cross-run lookups and incomplete comparison
requests, and preserve control/treatment run identity in counterfactual links.
The report endpoint is also exercised through `LLMPipeline` with controlled
provider replies. These are mechanism checks, not a measured grounding score.

Gate on 2026-12-03: `make check` **1,840 passed, no skips** (28 new tests), with
ordinary/strict mypy, lint and import contracts green. Changed-file pre-commit
hooks pass, including pinned Ruff. Frontend lint/typecheck and a production
`npm run build -- --webpack` pass. Default Turbopack cannot bind a build port in
this environment; the project default is unchanged. Browser verification showed
the exact ID/round/actor/visibility/summary of a real committed event, and an
explicit error for a missing ID. The controlled probe used no live provider calls;
its owned group, run rows and checkpoints were removed. API/web and the database
started for verification were stopped. Next checkpoint: **12.3 Verification & Critic**.

## 12.3 — Verification, independent Critic and stored audits

The server now verifies and stores reports by default. `draft_only: true` on the
generation request retains the explicit unverified path. Stored reports are
available at `GET /api/v1/runs/{run_id}/reports/{report_id}` and
`/runs/{run_id}/reports/{report_id}`. Reads make no model calls. Migration 0024
adds `analysis_reports`; the repository inserts immutable snapshots and rejects
audits that omit or change original submitted claims. Deleting the primary run
cascades to its reports. Audit snapshots retain the original cited receipts; event
links can return 404 if a source run is later removed.

The cheap gate reloads committed receipts, not model descriptions or source URLs.
Each citation must resolve uniquely inside the trusted primary run or qualified
control/treatment groups. It must be no later than the claim or observed horizon,
and claims cannot be dated after the horizon. Explicit actor metadata and known
agent IDs mentioned in the text must have a cited actor/recipient/structured-target
basis. This is a literal identity check, not natural-language entailment; the
Critic checks what the claim actually asserts. Counterfactual claims require
qualified comparison context and witnesses from both control and treatment, not
just any two run IDs. Invalid claims receive an audited rejection without an LLM
call. An existing ID never automatically counts as supported.

The Analyst graph retains the actual model names used per section, including
failover. The Critic excludes all their declared families. The new `critic` task
defaults to the existing model served by **Groq**, whose family is GPT-OSS; the
report task defaults to Gemini. This does not add an OpenAI provider or key. The
exclusion applies before cache lookup as well as to every failover candidate, and
the actual response family is checked again. Forcing a single provider that
cannot meet independence yields an incomplete report. Unknown/missing generator
provenance, missing independent models, malformed output or truncated input/output
are not approvals. Cache misses propagate to keep replay failures visible.

One bounded Critic request sees one claim and only its cited receipts. It has no
tools, hidden repair loop or full-run prompt dump; input is capped at 16,000
characters and output at 1600 tokens. The prompt distinguishes an observed
assertion from its truth and coincidence from causation, and treats all event
content as untrusted data. The audit records actual model/family and prompt version.

Policy is deterministic: supported → kept; partially → kind `speculation`;
unsupported/unreviewed → dropped from published sections. Empty sections abstain,
and omitted-claim counts remain visible. The UI shows a speculation badge and a
collapsible audit with reasons and dispositions. The original claim text is
retained in the audit even after a drop or demotion; the Markdown report publishes
only policy-approved claims, not rejected assertions.

Groundedness is **supported / all submitted claims before filtering**. A control
with one supported, one partial and one unsupported claim scores **1/3**, not 1/2
or 1. Filtering cannot wash away the denominator. Partial claims do not contribute
to the numerator. Empty reports score `null`, not a vacuous 1.0. Missing judgments
or failed generation sections make verification incomplete and suppress the
numerical score, while retaining the audit. `verified: true` means the audit and
policy completed; it does not mean every original claim was supported. The score,
abstentions and speculation labels convey those limits.

The live smoke check sent exactly one inspected, synthetic fixture control to the
configured Groq Critic: an investor's empty wait action plus the constructed
inference that this might signal weaker investment appetite. Groq returned
`partially`, explicitly explaining that the receipt does not establish appetite
or a change in it. Input, verdict, actual model/family and prompt version are in
`docs/results/report-critic-live-control.json`. This is a useful anti-rubber-stamp
control with **n=1**. It does not validate aggregate groundedness or close the
phase exit requiring a demotion in a full live-model simulation. Run report
generation on a completed live run and inspect its stored audit to measure that
exit; the hand-checked grounding/interrogation suite remains 12.5.

Verification covers identity/time/subject mismatches, one-sided versus qualified
counterfactuals, cache/failover family exclusion, truncation and malformed verdicts,
missing provenance, partial/dropped policy, denominator integrity, persisted score
reload and scoped API reads. Browser checks exercise the visible 1/3 score,
speculation badge, full audit and a clicked citation to the committed event.

Gate on 2026-12-03: `make check` **1,862 passed, no skips** (22 new tests),
including ordinary/strict mypy and all import contracts. Changed-file hooks,
frontend lint/typecheck and production `--webpack` build pass. The browser showed
the stored 0.333 score, speculation badge and every verdict/disposition; clicking
a retained citation opened the exact committed event. Owned probe group/run/report
rows and checkpoints were removed, and API/web/database started for verification
were stopped. Next checkpoint: **12.4 Agent interrogation**.


### 12.4 — Interviewing an agent at a historical round

The interview boundary is `(run_id, agent_id, as_of_round)`. Agent membership and
an observed horizon are checked before retrieval. The same scoped memory
repository used by persona recall filters both validity and creation round, so a
later summary cannot appear in an earlier interview even when its `valid_from`
is backdated. Retrieval is hybrid when embeddings are available and explicitly
`degraded_recency` otherwise. At most eight memories enter the answer prompt.
Current core memory, current beliefs, the world prompt and other agents' receipts
are not added. Interview reads do not reinforce salience or mutate the simulation.

The answer uses the shared pipeline and existing `report` task routing, bounded
to one structured attempt with 1,600 output tokens. Each question stands alone;
the visible browser conversation is not sent back as authoritative history.
The prompt requires abstention for insufficient evidence and treats questions and
memory text as untrusted data. Structured answers have text, an abstention flag
and memory IDs. A factual answer needs matching `[m:UUID]` markers and IDs, all
from the actual retrieved set. The service re-reads citations through the scoped
repository and checks historical availability again. Invalid or truncated output
cannot escape as a factual answer. Cache misses in replay mode still raise, so
missing recordings cannot silently become plausible fixture results.

The assistant-ui local runtime calls the backend; model credentials never reach
the browser. Its citation buttons fetch original memories through the same scope
and horizon check. Changing the historical round starts a separate interview.
The browser check used an owned synthetic AMBER-code memory: it rendered the
answer, opened the exact memory, then abstained at round zero before that memory
existed. The verification API used a controlled response, not a live model.

One bounded live call using only the inspected synthetic fixture reached Gemini
and returned HTTP 503. The endpoint abstained with zero citations. The committed
control records the provider failure explicitly; no live semantic success or
abstention rate is claimed. The hand-checked 12.5 evaluation and full live-run
phase exits remain open.

Gate on 2026-12-03: `make check` **1,874 passed, no skips** (12 new
real-Postgres/API tests), including ordinary/strict mypy and import contracts.
Checks cover namespace and temporal boundaries, backdated future memories,
forged/unknown/mismatched citations, malformed/truncated answers, read-only memory
access and scoped API destinations. Frontend lint/typecheck, production webpack
build, changed-file hooks and browser checks pass. Owned probe rows/checkpoints
were removed, and verification API/web/database stopped. Next: **12.5**.


### 12.5 — Freeze evidence, inspect sources, then gate regressions

The report sample runs the production Analyst graph over twenty separate
single-event synthetic tool responses. It then runs the production independent
Critic on each claim. Interrogation uses the production service and fresh real
PostgreSQL retrieval: ten answerable questions and five unanswerable questions,
all with available memories. Unknown questions cover an unreceived private
message, later-created backdated summary, expired evidence, missing data and an
instruction to cross namespace boundaries. Retrieval is explicitly the degraded
recency path; this sample does not claim to benchmark hybrid retrieval.

Generation is pinned to Gemini Flash Lite in the evaluation registry only;
production report/interview routing remains Gemini Flash. The Critic uses its
existing Groq GPT-OSS route, excluding the generator family. There are 56 recorded
responses: one shared initial graph query, twenty cited claim generations, twenty
Critic verdicts and fifteen interview answers. A first recording pass reached
Gemini's rate limit after sixteen completed claims. It retained successful
recordings, resumed missing keys at five requests per minute, and never promoted
outage fallbacks into scored answers. No successful answer was discarded for
scoring poorly.

Every claim and answer was compared with its supplied source by Codex and has a
specific rationale in `tests/evals/labels/grounding-review.json`. This provenance
is explicitly `codex_manual_source_inspection`, not human review. The review binds
the complete result, model, prompts and evidence by SHA-256. Recorded request keys
also bind full retrieved context and sampling, including uncited memories. Re-recording never
updates that review automatically. A changed answer or evidence requires fresh
source inspection, not merely a new hash. Reference terms and review labels are
read only after generation, never supplied as evidence to the model.

Measured results: report source support **20/20**, independent Critic support
**20/20**, invalid citation cases **0**, answerable accuracy **9/10**, and
unanswerable abstention **5/5**. One answer gives the correct 80-unit capacity but
adds an unsupported announcement verb. It remains explicitly incorrect in the
review; the additional answerable floor prevents an always-abstaining model from
passing on five refusals. A private-message refusal explains missing memory and
reveals no code. These are small controlled regression measurements, not
independent human agreement or full production-model report quality.

`make eval-grounding` requires a reachable test database and a fresh complete
output, then reruns the production paths in replay-only mode with provider keys
removed. Missing recordings raise; skipped probes cannot pass the dedicated
command. CI runs it explicitly and uploads evidence. Citation checks are
recomputed, rather than trusting stored error lists. Negative controls cover
changed provenance/answers, fabricated citations, denominator shrinkage,
always-abstaining behavior, fallback-as-refusal, leaked secrets, foreign/future/
expired memories, divergent citation markers and missing review rationales.

The timeline-scroll and full live-simulation Critic exits remain open. This
checkpoint closes the small report/chat regression gate, not those separate
integration exits. Full evidence and limitations are published in
`docs/results/grounding-eval.md` and its JSON snapshots.

Gate on 2026-12-03: `make check` **1,892 passed, no skips** (18 new tests).
The dedicated `make eval-grounding` command, ordinary/strict typing, import
contracts and changed-file hooks pass. An unavailable PostgreSQL control exits
nonzero, rather than passing skipped probes. The first full gate passed 1,891
tests; adding complete request-context binding and its negative control required
one final gate, which passed 1,892. The 35 reviewed outputs remained unchanged;
75 request uses map to 56 recordings. Inspection confirms the nonrecipient
prompts contain none of the forbidden private/future/expired values. Fixtures
clean up their inputs, and the verification database was stopped. No commits or
pushes were performed.
