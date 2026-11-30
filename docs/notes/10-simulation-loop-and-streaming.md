# 10 — Simulation loop and streaming

10.0 learning was marked complete on the user's instruction on 28 November 2026.
This note currently covers **10.1–10.4: scheduling through resolve/broadcast**.
Halting, streaming and run controls remain later subphases. Phase 9's two unverified exits
remain explicit in the roadmap; starting this phase does not establish them.

Activating all 16 agents every round multiplies retrieval, generation and repair
work before any outcomes can be broadcast. Under a bounded request/token budget,
that delays the first round and risks exhausting the budget mid-round. A smaller
active set limits fan-out. Synchronous activation collects proposals against the
same round-start state before the referee resolves them; asynchronous activation
can expose earlier moves to later actors, making order part of the intervention.
Even synchronous batches have selection and referee-order effects. Round-robin
is predictable, seeded randomization varies order reproducibly, and salience
concentrates attention on relevant events. None proves robustness; Phase 11 must
measure whether conclusions survive policy and turn-order changes.

An append-only event log records what the referee actually resolved. It supplies
both the memory write path and the UI with the same stable event identities,
visibility rules and ordering, avoiding memories of proposals that never happened.
SSE can reconnect with the last received event ID and backfill committed events;
retry and heartbeats support reconnection and detect idle connections. The later
streaming subphase must implement teardown and test duplicate/reconnect behavior.
Those mechanisms are not implemented by the scheduler.

`Scheduler` in `app/domain/scheduling.py` is pure code. `SelectionPolicy` has three
implementations: oldest-selection-first round-robin, descending salience, and
seeded random. Candidates carry stable agent IDs, patience, caller-supplied event
relevance in [0, 1], and the last committed selection round. The profile adapter
uses the same default patience (.5) and cadence function as the persona runtime.
Salience is relevance × (1 − patience): more patient agents respond less urgently.
This is a declared heuristic, not a validated behavioral model. The scheduler does not read events or enforce their audience itself. The later
round graph must derive any relevance scores from the agent-specific visible
feed; 10.2 provides that boundary but does not invent a semantic relevance metric.

The active-set cap is 4, 5 or 6 (default 4). Selected agents wait their existing
`1 + floor(4 × patience)` interval before becoming eligible again. If fewer agents
are due, the result may contain fewer selections, including zero. No provider
calls are made to fill idle slots. Fairness takes priority over policy preference.
For a fixed roster of size M, cap K and maximum gap N, let B = ceil(M/K).
An agent enters an oldest-first rescue queue after N − B + 1 rounds. Requiring
N ≥ maximum cadence + B − 1 ensures every rescue candidate is due. At most M−1
others precede it; draining the queue in batches of K bounds its gap by N.
For 16 agents, cap 4 and maximum cadence 5, the conservative minimum gap is 8.
Smaller windows can be feasible for some schedules, but this implementation
rejects them rather than claiming a guarantee its rescue policy cannot prove.

Rounds start at one, matching the referee. Never-selected agents count their wait
from round zero. Duplicate IDs, future/duplicate-round history, empty rosters,
invalid scores and already-broken fairness history fail explicitly. The guarantee
assumes a fixed roster, consecutive rounds, and faithfully persisted history.
Callers must commit each selected agent's new last-selection round atomically
with the resolved round, including failed/degraded turns. Merely previewing a
schedule changes no history. Persistence and failed-turn integration belong to
10.3–10.5; this subphase does not claim a durable simulation loop.

Randomness derives from SHA-256 of scheduler version, run seed and round number,
then a local RNG shuffles canonically sorted IDs. Input order and global random
state cannot change a decision. Serialized candidates and configuration suffice
for restart replay; no hidden RNG cursor exists. Each selection records policy
or fairness as its reason, elapsed wait, relevance, patience and score. The
schedule also records its seed, round, cap, fairness window and cooldown IDs.

Tests exercise 100 generated configurations for 100 consecutive rounds each,
including zero-relevance starvation targets and all five cadence values. They
check fairness, no early reactivation, cap/uniqueness, round-robin cycles, salience
ordering and fairness overrides, seeded variation, global RNG isolation,
input-order independence, serialized restart replay, profile/runtime cadence
agreement, idle rounds and invalid histories/configurations. These are scheduler
mechanism checks; the end-to-end 16-agent free-tier and streaming exits remain open.

A separate 100-round probe using the actual generated 16-profile roster (seed 7,
cap 4, fairness window 8) produces 400 selections per policy. Maximum observed
wait is 4 rounds for round-robin, 6 for salience and 5 for random; fairness overrides
occur 0, 270 and 211 times respectively. This illustrates policy preference versus
fairness and is not a behavioral simulation or a throughput benchmark.

10.1 validation: `make check` passes with **1,534 tests and no skips**, including real
Postgres integration checks. Strict mypy additionally passes on the scheduler and
persona runtime. The database was stopped after verification. No commit was made.

## 10.2 — Perception

`PerceptionService.for_agent` takes an immutable referee manifest/snapshot, an
agent ID and its last action round. The manifest supplies the trusted roster;
cross-run snapshots and agents absent from that roster are refused. It does not
write a cursor or read another run. For the next round R, the visible interval is
[last action round, R). A first action also sees initial round-zero events.
For example, an agent acting in round 3 saw only events through round 2; its next
feed must include round 3's resolved outcomes. Using a strictly greater lower
bound would permanently miss those outcomes. Caller history is only advanced
when a later executor commits the action/round, not when it previews perception.

The pure planner applies `audience_for` before projecting any event or deciding
what overflows. Public events reach the roster, DMs reach their actor and named
recipients, and private observations reach only their actor. A safe projection
contains ID, round, actor, event type, visibility and summary. Inspector payloads
and the other DM recipients are excluded. Canonical (round, ID) ordering is stable
when input order changes. Identical visible IDs deduplicate; conflicting visible
content with the same ID fails explicitly. Hidden events cannot change the slice,
summary input, event count or source digest. Within-round ID ordering is canonical,
not a claim of finer causal ordering than the referee's round semantics.

The default slice cap is 12 items (configurable 2–64). At or below the cap, every
new visible event is delivered verbatim and no model is called. Above the cap,
one slot holds a summary and the other slots hold the newest visible events.
Every older visible event is sent through compaction, in batches of eight by
default (configurable 2–32), with the previous bounded summary rolled forward.
Each input event text is capped at 400 characters and summaries at 900. Thus neither
one model request nor the rendered context grows with the entire run history.
The internal plan and original append-only snapshot still contain the source
records; they are not prompt context. Summary metadata has a fixed-size SHA-256
digest of the ordered safe source projection, plus event count and round span,
rather than an unbounded list of source IDs. It can be audited by recomputing the
same filtered projection from the retained snapshot.

Compaction reuses `memory.compact`, its structured-output checks and the existing
pipeline/router. Calls carry run/agent/round context; the ledger records run/agent
attribution. No private event is ever sent to another agent's compactor. Rolling
summaries are local to one call, so concurrent agents share no summary text.
A malformed or unavailable summary raises `PerceptionCompactionError` instead of
returning only the recent tail. Budget exhaustion and replay cache misses retain
their original exception types for the later run controller. The shared compactor
has an opt-in error-propagation flag; other memory consumers keep their prior
failure behavior. Cancellation is not swallowed.

This is semantic, lossy compaction, not lossless preservation of every fact. The
existing kept-facts check verifies the model's declared facts occur in its output;
it does not prove that every important input fact survived or that the model made
no unsupported inference. The retained source log and digest support inspection.
This subphase verifies visibility and bounded processing, not summary quality.

Tests compare the complete recent-plus-overflow set against an independent
visibility oracle over 100 generated feeds. They cover inclusive round boundaries,
zero-model small/empty feeds, exact cap transitions, duplicate IDs, payload stripping,
all overflow batches reaching the compactor, bounded rendered context, run/agent
scoping and errors that leave the source snapshot unchanged. Concurrent private
feeds are inspected at the model-input boundary; adding another agent's private
event cannot alter a visible result. A real-Postgres test initializes a run,
commits a purchase, reopens the connection pool, and constructs perception from
the persisted snapshot. Only the buyer/seller can receive the purchase DM; another
buyer receives only the public feed. This uses the real pipeline with a scripted
model, not live model output. No database migration or new prompt is required.

10.2 validation: **`make check`: 1,563 passed, no skips** (29 added tests), plus
strict mypy on the perception models/service and shared compactor. The test
database was stopped. No commit was created; 10.3 deliberation is next.

## 10.3 — Deliberation fan-out

The Phase-3 round graph still demonstrates a generic `speak` turn. The production
persona path now has its own single-round deliberation subgraph, composed by
`DeliberationService`. It accepts the immutable referee manifest, committed
snapshot and scheduler result. Preflight checks the run/next-round boundary,
seed, active-set cap/uniqueness, roster membership and supplied patience history.
The service returns a `DeliberationBatch` containing typed turns and an aligned
`RoundRequest`, ready for the referee in 10.4. It does not resolve actions, publish
events, advance scheduler/action history or expose a new run-control endpoint.

A `Send` contains only run UUID, round and agent ID. It carries no sibling state,
raw shared feed, model messages or memory capabilities. Inside the branch, the
service makes fresh copies of the trusted world/referee data, builds scoped
perception, obtains a run/agent-scoped `PersonaMemory` handle, and constructs an
`AgentFactory` instance with its own legal checker. The caller injects the memory
factory; production code can use `ScopedPersonaMemory` with the shared database
pool/embedder. All actors reuse the same pipeline/router for admission, ledger,
budget and provider state. These infrastructure objects are shared; mutable agent
context and model conversation history are not.

The existing persona path retrieves, packs bounded core/recalled evidence,
revises its own beliefs, and requests a structured typed action. When perception
is supplied, retrieval uses the existing intent-plus-goals strategy and keyword
construction. The raw feed is deliberately absent from that query, consistent
with Phase 6's dilution findings. The bounded visible feed is instead appended
as untrusted situation data to the persona's question in the existing prompt.
No prompt template changes, and calls without perception retain their prior
prompt/cache inputs. Event targets are limited to the recent visible slice;
compacted historical events remain inspectable in the source log but are not
silently expanded into an unbounded target catalog. Run/agent/round checks reject
mis-scoped perception or memory before model work.

Each branch returns an `AgentDeliberation` with its typed proposal, source,
next-due round, evidence IDs, private rejection records and an optional failure
code. A malformed completion or ordinary provider failure is already converted
by the persona into `wait`. The graph also catches branch/retrieval exceptions
and returns a failed `wait` for that actor, logging an error code rather than the
exception's potentially private text. These outcomes count as failed turns;
a model choosing `wait` normally does not. Failed outcomes cannot carry a non-wait
action. The repository's typed `wait` is the roadmap's `do_nothing` behavior.

Budget errors now propagate out of the persona and are collected as explicit
`budget_exhausted` turns and a batch flag. Siblings can finish so the later halt
controller has a complete partial trace. This subphase neither reserves in-flight
token budgets nor enforces a hard ceiling or error-budget pause; those remain
10.5. Strict cache misses still fail replay, and cancellation is not converted to
a behavioral wait (LangGraph wraps node cancellation in `NodeCancelledError`).
The existing per-agent belief revision can write scoped memory during a turn;
world resources and resolved events are untouched by deliberation. Atomic round
history and crash-safe orchestration still belong to later subphases.

The result reducer keys by actor, accepts identical replay updates and rejects
conflicting replacements. The deferred `collect` node checks exactly one result
per active agent and returns them in scheduler selection order, independent of
completion order. An empty due set still reaches the collector with an empty
batch. Graph/checkpoint state contains only plain data; model objects, SQL handles,
raw feeds and retrieved memories never enter the checkpoint. The subgraph can
be compiled with a checkpointer, with a distinct thread per run/round; the service
currently invokes it in-process. It does not claim the Phase-10 kill/resume exit.

Tests use an explicit completion barrier to prove six branches start together
and collection waits for the last one. They cover branch failures with siblings
preserved, budget/replay/cancellation behavior, wrong-actor results, reducer replay,
checkpoint serialization and completed resume. Real persona prompts are inspected
for isolation of goals, feed, core and recalled memories. Wrong-run memory is
refused before model calls. A fake-clock test runs three concurrent six-agent
batches through one pipeline and its real Google 15-RPM limiter: all 18 calls
complete and the clock advances by at least the required 12 seconds. This is an
admission mechanism check with scripted models, not a live free-tier benchmark.
Postgres integration uses actual scoped SQL retrieval and core blocks; one case
produces an admitted, cited `buy` proposal while proving that cash, inventory and
events still match the input snapshot. The referee applies it in 10.4, not here.

10.3 validation: **`make check`: 1,583 passed, no skips** (20 added tests), plus
strict mypy on the graph/service/result models and persona runtime. The stress
test clock yields to concurrent tasks and advances past floating-point precision;
log capture is independent of previously cached suite loggers. The database was
stopped after verification. No commit was created; 10.4 resolve/broadcast is next.

## 10.4 — Resolve and broadcast

`BroadcastService.resolve_and_broadcast` consumes the typed deliberation batch
and its scheduler record. Under the existing referee run lock, the pure referee
resolves the batch and the service stores both its receipt/resource effects and
a new `RoundSnapshot` in one SQL transaction. Snapshot failure rolls the entire
round back. No model/provider call occurs while that world-state lock is held.
The snapshot contains dynamic world state and committed events, active-set reasons,
selection/action histories, per-agent deliberation outcomes, metrics, audience
receipts, social exposure and token usage. Static reviewed world data remains in the run's immutable referee manifest.
This is backend storage; a model still receives only its scoped perception.

A fingerprint binds the proposals, per-turn outcome metadata and schedule. Merely
reordering an equivalent action batch is harmless; changing the scheduler or any
outcome metadata conflicts with an existing snapshot. Once complete, replay returns
the persisted receipt without resolving, recounting reach or writing memory again.
The old raw referee service refuses new rounds for a run already using snapshots,
so it cannot bypass delivery ordering. A legacy run that has already committed
rounds through the raw referee cannot be silently adopted without its missing
snapshots; start this path from an initialized run.

Metrics are code, not model output. Accepted/rejected counts, attempted action-type
counts and visibility counts increment from this round's resolutions. Resource
aggregates apply the referee's audited decimal deltas to prior totals; the first
round starts from the initial resource ledger. Full historical events are not
rescanned to count activity. Cumulative event counts cover broadcast outcomes,
including private rejection records and waits, rather than round-zero setup.
Model/branch failures are counted separately from referee-rejected actions.

The dynamic L3 representation is a directed `observer → actor` exposure graph.
For each committed outcome, the same audience rule used by perception and memory
produces a sorted receipt of entitled viewers. Non-self, in-roster edges count
exposures; an actor's reach is its number of distinct external observers. Repeated
public posts increment exposure counts without inflating distinct reach. Private
observations have zero external reach, and a purchase DM reaches only buyer and
seller. These are audience eligibility records, not proof of model attention or
human readership. They do not rewrite reviewed trust, create follows edges, or
mutate the static world-entity graph. A rejected purchase yields only its private
rejection outcome, never a successful trade event or another agent's memory.

Memory work deliberately happens after the world transaction commits. Migration
`0018` adds a durable pending-delivery record alongside the snapshot. A worker
claims a database-clock lease (300 seconds by default, configurable 30–3600), then
passes only that receipt's resolved events and trusted roster to the existing
memory writer. Model scoring/embedding run outside the referee transaction. A
completed delivery stores its write result and clears the lease. Failure leaves
an error code and a retryable pending record; cooperative cancellation releases
its lease when the database is available. The next round is refused until the
previous round's delivery is complete. `retry_memory(run_id, round)` works after
restart without regenerating proposals or applying resource changes again.

A competing worker receives `BroadcastInProgress` while a lease is live. An expired
lease can be reclaimed after a crash; finalization and cleanup compare the lease
UUID, so a stale worker cannot overwrite or reset a newer worker's receipt. There
is no heartbeat yet: a delivery exceeding its lease may be retried concurrently.
Delivery is at least once, not exactly-once provider execution. In particular,
a crash after memory commit but before acknowledgement may repeat scoring. The
existing source-event/text dedupe key prevents duplicate observation rows and
reapplying closures to duplicate inserts. The stored memory result describes the
successful delivery attempt (which can report skipped duplicates), not a lifetime
count of observations. This recovery boundary is tested explicitly.

Usage totals come from the shared pipeline ledger. Pending snapshots contain a
provisional cut; completion includes deliberation, repairs and memory-delivery
attempts through that cut. Per-round usage is the difference from the preceding
completed snapshot, not an invented estimate per active agent. Cache-hit token
usage is retained but not billable; estimated calls are marked. The application
already uses `PostgresLedger`, so a restarted worker retains the full history.
A ledger missing prior totals cannot advance the next round. Completed snapshots
remain frozen even when later work adds ledger entries. Costs incurred by a stale
worker after a winning delivery completes remain in the run ledger and can enter
a later usage cut; this is not an exactly-once billing or provider-invoice claim.

Last-selection history advances for every scheduled turn, including failed waits.
Last-action history advances for model/repair/validation-fallback/provider-error
turns that reached the persona path. Early branch/budget failures and `not_due`
leave it unchanged, so a later perception does not silently discard unseen input.
The multi-round executor must consume these histories; it is not implemented here.
The Phase-3 demonstration graph/API is still distinct. Streaming delivery and
run halting/control policies remain 10.5–10.7.

Tests compare incremental metrics with independent full-state resource sums over
100 generated action batches. Real Postgres verifies atomic snapshot rollback,
private/DM/public audiences, replay and restart, blocked future rounds, lost memory
acknowledgement, concurrent delivery ownership, expired lease fencing, cancellation,
lease constraints, idle rounds and missing ledger history. A complete service-level
path retrieves real scoped evidence, proposes a cited purchase, resolves it, writes
observations, and gives the next perception only the entitled outcome. Model calls
are scripted through the real pipeline; no live behavioral/free-tier exit is claimed.

10.4 validation: **`make check`: 1,609 passed, no skips** (26 added tests), plus
strict mypy on snapshot models, repository and broadcast/referee services. Migration
`0018` was applied to the local development database. The database was stopped
after verification. No commit was created; 10.5 halting/budget is next.

## 10.5 — Round boundaries, halting and partial reports

`ExecutionService.execute` now composes the scheduler, isolated deliberation,
atomic referee/snapshot commit and post-commit memory delivery. It consumes the
persisted last-selection and last-action histories each round. This is a service
entry point; the Phase-3 demo/API is still distinct. Streaming and interactive
pause/resume integration remain 10.6 and 10.7.

The policy checks budget exhaustion first, then the error budget, then the round
limit, then convergence. More than 20% failed selected turns pauses execution;
1/5 continues, 1/4 pauses, and an empty active set has no failures. A deliberate
model `wait` is successful. Typed failures retain their sources and safe error
codes in the snapshot. Valid sibling proposals and failed waits resolve together
before a collected budget/error stop; the pending memory receipt makes the
unfinished delivery explicit. No memory model call follows such a batch signal.

Convergence means three consecutive round observations whose metric coordinates
have a total range no greater than the configured tolerance (zero by default).
The vector includes individual resource balances, product holdings and prices,
launches/features/trials, per-round accepted/rejected action counts by type, failed
turn count and entitled external exposures. Lifetime event counts and token spend
are excluded because they grow even in a stable state. Individual balances avoid
mistaking a conserved transfer for no change. Comparing the whole window avoids
small adjacent changes concealing larger drift. Every roster member must have
been selected in that window and every turn must have succeeded. This conservative
coverage rule prevents three cooldown-only rounds from looking like convergence;
large or patient rosters may reach the round limit instead. These numerical proxies
do not establish semantic or scientific equilibrium. Convergence can be disabled.

Migration `0019` stores the execution policy and outcome separately from the
existing authoritative round snapshots. A report contains the initial run/state,
ordered receipts, current persistent-ledger usage and a typed stop reason/status.
It round-trips through JSON, including zero completed rounds. Reopening a stopped
execution returns its report without restarting it; changing its policy is refused.
A second executor is rejected while one owns the running record. A fresh service
can inspect a paused or budget-stopped execution without regenerating proposals.

Importance scoring and reconciliation previously caught every LLM error and
substituted heuristic scores or ADD decisions. They now propagate budget and
missing-recording errors; ordinary provider failures keep the prior fallbacks.
This prevents a delivery from silently completing after a control error.

Budget exhaustion during memory work leaves the already committed resource/events
intact, releases the delivery lease back to pending, and returns a partial report.
Ordinary memory-delivery failure pauses with an exception class as its reason code.
Missing recordings and cancellation propagate rather than becoming fabricated
outcomes. Cancellation/crash can leave an execution marked running, with its durable
receipts still inspectable; cooperative controls and crash recovery are 10.7.
There is no automatic lease takeover for the executor in this subphase.

The existing router budget is an admission threshold based on recorded billable
usage, not a hard provider-token reservation. Calls already admitted concurrently
can overshoot the ceiling. The executor also checks recorded spend after successful
memory delivery, so a response that crosses the threshold cannot start another
round. Cache replay still precedes provider budget checks. A one-token guard test
uses the actual persona graph, router and Postgres ledger: an already-exhausted run
makes zero provider calls; a fresh run can admit up to its four active calls before
usage is recorded, then stops after round one. Wait-only delivery can finish without
another model call. A separate real-router test exhausts memory scoring and checks
that public events remain committed with pending delivery. Models are scripted;
no live free-tier timing, exact provider-invoice cap or restart/resume exit is claimed.

10.5 validation: **`make check`: 1,644 passed, no skips** (35 added tests), plus
strict mypy on the new domain/repository/executor and the modified broadcast,
importance and reconciliation modules. Migration `0019` was applied to the local
development database. Changes remain uncommitted. 10.6 streaming is next.

## 10.6 — Durable inspector streaming

`GET /api/v1/runs/{run_id}/stream` now serves `text/event-stream`. The route uses
an app-scoped `RunStreamService` and `RunEventBus`; executors can take that same
bus through their optional `bus` argument. The bus carries coalesced wakeups,
not payload queues. Each connection owns one event flag and its response iterator;
no publisher/background task is created per subscriber. Reading the journal also
polls once per second, so commits from another process, belief writers, or a worker
that crashed before notifying still arrive without relying on a local wakeup.

Migration `0020` adds the `run_stream` journal. Its `(run_id, sequence)` cursor is
allocated while holding the existing referee-run row lock. Every producer uses
that lock until commit, so sequence order is also commit order. A global database
identity alone would be wrong: transaction B could commit a larger ID while A's
smaller ID remained invisible, and reconnecting after B would permanently skip A.
Stable per-run message keys preserve the first committed record on retries.
An aborted transaction publishes nothing and leaves no cursor gap.

The eight event names match PRD §12.3:

| Type | Durable publication boundary |
|---|---|
| `round_started` | Selected schedule committed before deliberation begins |
| `action` | Collected typed turn/proposal committed with referee effects and snapshot |
| `event` | Referee outcome committed in that same world transaction |
| `belief_changed` | Existing private belief timeline committed with its revision |
| `metrics` | Incremental metrics committed with the round snapshot |
| `round_done` | Memory delivery acknowledged complete, including usage and write result |
| `error` | Controlled budget/error-budget/delivery stop, with safe reason/type codes |
| `run_done` | Executor returns its stored outcome, including a paused/stopped partial run |

These are inspector records, including private events and belief revisions, not
an agent perception feed. Deliberation still receives only its scoped feed and
memory capability. Action records describe committed proposals; successful and
rejected outcomes are distinguished by referee event data. No successful trade is
invented for a rejected proposal. Belief changes can precede action resolution
because the existing persona revises beliefs before proposing its action. Legacy
memory-only runs without a referee run retain their prior belief timeline without
creating a stream. Existing pre-0020 histories are not retroactively synthesized.

A reconnect supplies `Last-Event-ID: <run UUID>:<sequence>`. The endpoint validates
that the cursor belongs to this run and names a committed record before starting
the response. Unknown runs return 404; malformed, foreign or future cursors return
422. Backfill reads at most 128 records at a time in increasing sequence order.
Registration happens before backfill, and the wakeup is cleared before querying,
closing the gap between catching up and waiting for a new commit. Slow readers
hold one bounded page, not an ever-growing in-memory queue. Database sessions end
before yielding frames or waiting; idle subscribers hold no pool checkout.

Frames contain one JSON data line; JSON escaping prevents event text containing
newlines from injecting SSE fields. Responses disable caching/proxy buffering.
Comment heartbeats are emitted every 15 seconds, without IDs, so they do not move
a reconnect cursor. `run_done` ends the response; reconnecting at that acknowledged
terminal cursor returns HTTP 204 to stop native EventSource retry loops. Clients
can close their EventSource upon `run_done`. In the current 10.5 executor this
also marks return after a pause; interactive resume and its stream lifecycle are
part of 10.7. Cancellation/disconnect releases the subscription through `finally`;
closing the app's bus wakes waiting readers. There is no session held across idle
waits, no listener task to orphan, and no simulated outcome from a missing recording.

The focused tests check transaction ordering with overlapping writers, rollback,
retry deduplication, journal failure rolling back world effects, run isolation,
261-record pagination, cursor validation, terminal 204, query-to-wait races,
heartbeats, cancellation/shutdown, a fresh service after disposing its old pool,
actual executor event order and safe partial-stop markers. Three simultaneous
subscribers receive identical traces and return to their original asyncio task set.

A real browser check used three background in-app browser tabs, each running
native `EventSource`, against the real SSE route and a two-round service executor
with scripted model responses. All three received exactly the same 23 IDs and event
kinds, ending in `run_done`. Server subscriptions moved 3 → 0, asyncio tasks 9 → 3,
and checked-out database connections remained 0 after completion. Temporary tabs,
the probe server and its scoped development-database records were cleaned up.
This verifies streaming transport and cleanup; it does not claim the Phase-10 live
16-agent/free-tier or product-UI latency exits. Run creation/control integration
with semantic/core lifecycle and crash recovery remains 10.7.

10.6 validation: **`make check`: 1,668 passed, no skips** (24 added tests), plus
strict mypy on stream contracts, the bus, journal repository and stream service.
Migration `0020` was applied locally. The three-tab native EventSource check passed;
its server, browser tabs and scoped probe data were cleaned up. Changes remain
uncommitted. 10.7 run control, lifecycle composition and crash recovery are next.

## 10.7 — Managed runs, control and recovery

The application now wires a managed run service to the shared pipeline, Postgres
checkpointer, scoped persona memory, broadcaster, semantic lifecycle and stream
bus. This is the product execution path; the earlier imperative executor remains
a backwards-compatible test/helper path and supplies the common report reader.
Managed threads use `simulation:<run UUID>`, separate from the Phase-3 demo and
world-builder threads. Checkpoints use synchronous durability and plain JSON state.

The API adds:

| Method/path | Result |
|---|---|
| `POST /api/v1/runs` | Create a run from an approved stored world and start its worker |
| `GET /api/v1/runs/{id}` | Initial/configured state, committed receipts, usage, status and requested action |
| `POST /api/v1/runs/{id}/pause` | Persist a pause request; return 202 before the current stage necessarily ends |
| `POST /api/v1/runs/{id}/resume` | Resume an interrupt or recover an orphaned worker after restart |
| `POST /api/v1/runs/{id}/cancel` | Persist cancellation; stop in-flight work and retain a valid partial trace |

Creation accepts `world_id`, `seed`, `rounds`, `carry_memory` (default **false**),
convergence/scheduler settings and optional per-agent questions/risk inputs.
`setup` explicitly supplies ownership, prices, holdings, action terms, initial
round-zero events and executable bindings where the reviewed world requires them.
The existing referee validates those bindings; missing code enforcement is a 422,
not a silent LLM interpretation. Unknown/unapproved stored worlds return 404.
Options and the world configuration are frozen before starting. Request bodies
cannot change them through controls. Unknown managed runs return 404 and terminal
runs reject changes with 409. The response separates requested intent from actual
checkpoint status, so a 202 pause response does not falsely claim work has stopped.

The graph is:

`prepare → gate → plan → propose → resolve → gate → deliver → gate → … → finish`.

The proposal batch is checkpointed before resolution. Replaying a resolve node
uses that exact typed batch and the existing fingerprinted receipt. Replaying a
delivery uses its committed events, not another persona turn. A pause interrupts
at a gate, before the next round or before memory delivery. In particular, a
world round may already be committed while its delivery remains pending; the
report states that boundary explicitly. Resume uses `Command(resume=True)` for
saved interrupts and the pending checkpoint for an interrupted process/node.
Error-budget and delivery pauses can be inspected and resumed without reproposing
their round. Once inspected, the same failed batch does not immediately pause
again; the next round gets a fresh error-budget check.

Controlled pauses do **not** emit `run_done`, so an existing SSE connection stays
open with heartbeats through pause/resume. Terminal completion, cancellation and
budget stops do emit it. Earlier unmanaged 10.5 records retain their historical
stream semantics and are not silently adopted as managed executions. Unexpected
errors, including missing recordings, remain explicit and pause with a safe error
class; resuming retries the failed node rather than inventing a simulated result.

Migration `0021` stores immutable managed options, requested intent, a control
revision and the final-publication seal. Actual execution status stays in the
existing report record. Pauses and worker ownership survive API-process changes.
A resume arriving while another worker is saving its interrupt cannot be lost:
the old worker rechecks intent after invocation, and the new dispatcher retries
ownership during the pause/resume handoff. App shutdown cancels owned workers and
waits for their cleanup before closing checkpoints, the bus and database. Startup
does not silently restart model spending: an orphaned run is recovered by its
explicit resume endpoint.

Each active worker holds a dedicated PostgreSQL session advisory lock for its
run. It holds no world transaction across model admission and does not monopolize
an application-pool checkout. A second worker cannot advance the same graph;
closing or killing the process releases ownership. If the ownership connection
is lost, the owner capability is invalidated and its task is cancelled. Managed
broadcast writes require that capability, and the raw referee path cannot bypass
the snapshot lifecycle. Acquiring a new exclusive owner proves the old managed
writer is gone, so an orphaned `delivering` receipt can be reset to pending and
retried immediately instead of waiting for the generic delivery lease to expire.
Lease tokens still fence stale acknowledgement/cleanup. This does not claim
exactly-once provider execution: a crash after memory commit may repeat scoring,
while source dedupe prevents duplicate observations or closures. Spend remains in
the persistent ledger.

Cancellation is observed by a small worker monitor even while a persona is waiting
for admission. It cancels graph work, rolls back uncommitted work and releases
owned delivery leases. Already committed outcomes/observations remain inspectable;
no semantic export is performed for a cancelled or budget-stopped partial run.
After the last round, the gate seals the finished simulation under the same row
lock used for controls and sets `finalizing`. Semantic publication can then be
retried after a crash, but late pause/cancel is rejected. This prevents a completed
learning source from becoming cancelled after its facts have been published.
Resume remains available to retry an interrupted/failed finalization.

The graph invokes the existing semantic prepare hook before observations, freezing
both the empty/default-off manifest and opt-in imports. Imports stay qualified as
prior simulation learning, scoped to the same immutable world and owner, with
original citations. Completed runs invoke the existing idempotent finish hook.
Every actual persona turn reads its own core-memory block through
`ScopedPersonaMemory`; a test inspects the real model prompt for that standing
policy. If no embedder is configured, retrieval explicitly degrades to scoped,
time-filtered recency results with a `degraded_recency` component, rather than
inventing embeddings or turning every agent into a failed branch. This fallback
is not claimed to match the measured hybrid retriever's semantic quality.

Recovery verification really sends `SIGKILL` in a separate worker process at
round 7 of a 15-round, eight-agent run, at **two** boundaries: after acknowledgement
but before the graph node checkpoints, and after memory commit but before
acknowledgement. Each recovered run is compared with an uninterrupted pass using
the same run identity. Event IDs and full event payloads, final balances and
`(agent, memory dedupe key)` sets match exactly, with no duplicate observations or
completion event. The second case also proves immediate orphan-lease recovery.
A separate check terminates only the test run's ownership backend and verifies
that its stale worker stops before a replacement completes the run.

Concurrency verification uses two actual persona graphs through one shared router,
a contended one-request-per-minute bucket and a yielding fake clock. Both runs
finish three rounds; both run IDs receive admission within the first eight grants,
the queue drains, and resolved event IDs stay isolated. The fake clock avoids
spending live quota or waiting real minutes; it proves admission/concurrency
mechanics, not free-tier latency or provider behavior. Other tests exercise API
creation/control errors, carry-over off/on, real core reading and semantic finish,
finalization sealing/recovery, active cancellation, default-off input validation,
paused-stream behavior, cross-worker handoff and ownership guards.

The focused regression commands are:

- `uv run pytest tests/integration/test_run_controls.py tests/unit/test_run_control_options.py`
- `uv run pytest tests/integration/test_run_controls.py -k sigkill`
- `uv run pytest tests/integration/test_run_controls.py -k priority_queue`

The live 16-agent × 15-round free-tier target and actual product-UI timing remain
unverified. For the first, start `SIMUFISH_LLM_MODE=live make api`, create a reviewed
16-agent run with `rounds: 15` and convergence disabled, then time
`curl -N --max-time 1200 http://localhost:8000/api/v1/runs/<id>/stream` and inspect
`GET /runs/<id>` plus `GET /runs/<id>/cost` for completion and ≤500k billable tokens.
The UI check requires the product run view, then `make dev` and browser timing from
start to the first visible round. These remain phase exits, not claims inferred
from scripted models or the earlier SSE transport probe.

10.7 validation: **`make check`: 1,692 passed, no skips** (24 added tests), plus
strict mypy on control contracts, graph, ownership, repository, manager and persona
memory. Migration `0021` was applied to the local development database. Both real
round-7 kill boundaries, lock-backend termination, control handoff and contended
concurrent-run tests passed. No live provider calls or commits were made. The
managed loop/control work is complete; the phase remains partially verified until
the live free-tier and product-UI timing exits are measured.
