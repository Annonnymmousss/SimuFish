# 10 — Simulation loop and streaming

10.0 learning was marked complete on the user's instruction on 28 November 2026.
This note currently covers **10.1–10.3: scheduling, perception and deliberation**.
Resolution/broadcast, halting, streaming and run controls remain later subphases. Phase 9's two unverified exits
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
