# Changelog

Entries are added as each roadmap subphase lands. Format: `phase · what landed`.

## [Unreleased]

### Phase 14 — Hardening, deploy & showcase
- New walkthrough video and GIF of the redesigned interface.
  - `demo/walkthrough.mp4`: 2:59 at 1920×1200, narrated by Kokoro, a local
    neural voice, through the new `--tts` hook. `docs/assets/demo.gif` is its
    world-graph segment. Every shot is the real app.
  - **Found while making it:** the recorder's videos had been running long.
    - Screencast frames arrive in bursts less than a thirtieth of a second
      apart, and ffmpeg's concat demuxer gave each image at least one frame of
      its own. The capture now goes onto a fixed 30 fps clock and is muxed as
      an image sequence of exact length.
    - Narration was synthesised between scenes, freezing the screen with
      seconds of silence. It is now synthesised before capture starts.
    - Scenes can declare `prepare` steps (navigation, waits) that run off the
      record, so the video has no loading frames.
    - Captions now change when a scene starts, not after its steps.
  - The recorder captures at 4/3 device scale (1920 px wide) and draws a
    cursor and click ring. Title cards and captions are restyled flat to match
    the new theme, with no gradient.
- Interface redesign: a quieter monochrome theme and MiroFish-style relationship
  webs. There are no gradients, and the only colour is a solid categorical
  palette for graph groups.
  - **Shell.** The sidebar is replaced by one top bar: a monospaced wordmark,
    a segmented control for Scenarios, Runs and Compare, then backend
    readiness as a dot, the write key behind a key icon, and the theme
    toggle. Cards are flat, with hairline borders and no ring. Badges and
    table headers are monospaced. The radius drops to 6 px. Pages open with a
    shared `PageHeader` (an eyebrow label, heading and description).
  - **Graphs** (`features/graph/force-graph.tsx`). Coloured dots with labels,
    curved links weighted by strength, an entity-type legend, and a
    node-details panel with clickable links. Hovering or selecting a node
    highlights its neighbourhood. The world page puts the graph beside stat
    tiles and persona cards and switches between entities and the agent trust
    web. The run page shows an agent interaction web next to a live console.
    - The interaction web counts accepted actions aimed at another agent, at
      another agent's event (resolved to its author) or at a world entity.
      Checked on synthetic records; every stored local run used stub models
      and only waited, so none has real interactions to draw.
  - **Deviation from PRD 11.1.** The layout is now `d3-force`, run to rest
    once and deterministic, instead of `dagre`, which is removed. React Flow
    still renders, pans and zooms; nothing animates, and no physics is
    hand-written.
  - **Found while checking.** React Flow's first fit can run before the
    surrounding grid settles, leaving the web at half size. The graph now
    re-fits when its canvas resizes. Fit padding is given as `"8%"`: in React
    Flow 13 a bare number is read as pixels.
- 14.3/14.4 review fixes.
  - The key check compared a latin-1 decode of the header with the UTF-8
    bytes of the key, so a non-ASCII key could never match. It now compares
    raw bytes.
  - The frontend read `localStorage` unguarded. A browser that blocks storage
    threw on every write, even on a deployment with no key. Reads and writes
    of the key are now guarded and treated as "no key".
  - Two reads are POSTs and so need the key: the retrieval preview, which
    embeds and reranks, and the declared-paths config comparison. The 401
    message said "Writes are locked", which is wrong for those two panels. It
    now says the action needs the write key, or that the key set was refused.
    `docs/SECURITY.md` names both endpoints.
  - `scripts/architecture.py` deleted everything after the BEGIN marker when
    the END marker was missing. It now refuses to rewrite.
- 14.3 security basics and 14.4 docs.
  - **Write key** (`app/api/security.py`). Every non-GET request under
    `/api/v1` needs `X-API-Key` when `SIMUFISH_API_KEY` is set; reads stay
    open. The line is drawn by method, so a new write endpoint is protected
    without opting in. The comparison is constant-time. OpenAPI declares the
    scheme.
    - The first version was a router-level FastAPI dependency. Its tests
      showed FastAPI resolving the route's database-session dependency first:
      an anonymous POST got a 503 instead of a 401, which in production means
      opening a session for a caller about to be refused. It is now ASGI
      middleware that runs before routing and before the body is read.
  - **Production guard.** `app_env=prod` refuses to start without a key of 24
    or more characters, with `*` among the CORS origins, or with a bundle cap
    below the body cap.
  - **CORS** is an allowlist from config, with explicit methods and headers
    and no credentials (the API uses no cookies).
  - **Body caps** (`app/api/limits.py`). 1 MiB by default and 64 MiB for
    bundle import, checked against `Content-Length` and counted while a
    chunked body streams in. Found live: the streaming cap returned 400,
    because FastAPI converts any error raised while it parses a body into its
    own 400. The middleware now sends the 413 itself and drops the app's
    response. The unit test missed this because its endpoint read the raw
    body; it now parses JSON like real routes.
  - **Frontend.** The key is never in the bundle (`NEXT_PUBLIC_*` is public).
    A "Set write key" control in the sidebar keeps it in the browser's
    `localStorage`, `request()` attaches it to writes only, and a 401 reads
    "Writes are locked on this deployment".
  - **Verified live** against a real server and Postgres:
    - 401 without a key and with a wrong one; 201 with the right one;
    - 413 for a 1.5 MB body, both declared and chunked;
    - CORS preflight allowed for the listed origin and refused for another;
    - in the UI, a create refused with the locked message, then accepted once
      the key was set in the sidebar.
  - **Prompt injection** (`docs/SECURITY.md`). Seed documents are untrusted.
    The defences are structural:
    - schema-constrained output;
    - every fact must cite a span `locate()` finds in the sources;
    - nothing a model writes is executed (no `eval`, `exec`, subprocess,
      `pickle` or YAML loading in `app/`);
    - human approval before any run;
    - React and `react-markdown` (without `rehype-raw`) escape everything.

    Known gap: the world-build prompts do not yet call source text untrusted.
    Changing them invalidates the extraction-eval fixtures, so it should land
    with a re-record.
  - **Dependency audit.**
    - npm reported 13 advisories (1 critical, 5 high, 7 moderate). Every
      critical and high one came through the `shadcn` CLI, which was a
      runtime dependency. It is a build-time tool, so it moved to
      `devDependencies`.
    - Next.js went from 16.4.2 to 16.5.1 for its own advisories, and
      `npm audit fix` cleared the rest: 0 left. The frontend type-checks,
      lints and builds.
    - `make deps-audit` runs `pip-audit` over the locked Python set and then
      `npm audit`. The Python half was not run in this session (see the
      roadmap).
  - **Docs.**
    - `README.md` rewritten: what it does, a `make demo` quickstart that
      needs only Docker, a mermaid architecture diagram, a 478 KB demo GIF,
      and measured numbers with their caveats.
    - `docs/ARCHITECTURE.md`: its import diagram is generated by
      `scripts/architecture.py`, and `tests/unit/test_architecture_doc.py`
      fails when it is stale. Edges are sorted by layer, not discovery,
      because set order varies with hash seeding.
    - `docs/SECURITY.md`, `docs/results/README.md` (every report with the
      command that produces it) and `docs/MEMORY.md` (705 lines; constants
      cited to file and line, benchmarks to results files; spot-checked).
  - **Found while writing `MEMORY.md`:** production persona retrieval differs
    from what Phase 6 measured in three ways.
    - It runs composite/MMR scoring, which 6.3 did not adopt (0.728 vs 0.777).
    - It weights social proof at 0.3 × herd bias, not zero.
    - It includes goals in the query, which the ablation measured at −0.164
      nDCG.

    Recorded as open questions; behaviour unchanged.
  - Tests (22 new): write key, CORS, production guard and body caps
    (`test_api_security.py`), and the architecture doc
    (`test_architecture_doc.py`).
- 14.2 follow-up: a recorded demo run, a narrated showcase video, and
  `make demo` verified end to end.
  - **`scripts/showcase.py`** records a narrated video of the running app: it
    drives the installed Chrome headless over the DevTools protocol (no
    Playwright download), captures a screencast, speaks each scene with macOS
    `say`, draws captions inside the page and muxes with ffmpeg. Scenes are
    data (`demo/showcase.scenes.json`); a scene lasts as long as its steps or
    its narration, whichever is longer. Two things went wrong first:
    - The DevTools reader awaited event handlers inline, and a frame handler
      awaits an ack only that reader delivers: a deadlock. Handlers now run
      as tasks.
    - Screencast frames change size between pages, and libx264 needs one even
      size; frames are scaled and padded to 1440×900.
  - **`demo/showcase.mp4`** (2:34, 4.4 MB; git-ignored and excluded from the
    image, because the repo's pre-commit hook caps files at 512 KB; publish it
    as a release asset) walks
    scenario → build review with citations → immutable world → a live run →
    metrics and timeline → agent interviews → configuration → bundles.
  - **`demo/hr-tech-entrant-india.bundle.json.gz`**: a live 8-round, 16-agent run
    (120,341 tokens, 87 calls, $0.0373). Deleted, re-imported and re-exported,
    it matches the original row for row (only `exported_at` differs).
  - Found while recording, about launching runs: an action is offered to an
    agent only if the launch gives it an `action_risks` entry at or below the
    persona's risk tolerance, and only if the run's terms cover it. A launch
    with neither leaves every agent able only to wait. That is the design;
    nothing in the UI says so yet.
  - Every agent still waited with the risks set. With Gemini's daily quota
    spent and Ollama absent, only Groq `gpt-oss-20b` answered. Most agents
    chose to wait, citing too few independent sources; the few non-wait
    proposals failed validation. The analyst report abstained on every
    section rather than invent claims.
  - **Fixed:** `make demo` imported every `demo/*.json`, including the scene
    script, and `BundleService._validate` crashed on a JSON list. Bundles are
    now `*.bundle.json[.gz]`, and a non-object is a validation error (1 new test).
  - Bundles can be gzipped: `scripts.bundle` writes gzip for a `.gz` path
    (fixed header timestamp, so re-exports stay byte-identical) and detects it
    on import by magic bytes. The demo bundle is 1.15 MB raw, 158 KB gzipped,
    which is what fits it under the pre-commit hook's 512 KB limit (3 new tests).
  - `make demo` ran end to end: images built, seed skipped 2, bundle import
    idempotent, API and web serving the imported run.
- 14.2 ops: migrations on boot, run bundles, log hygiene and graceful
  shutdown.
  - **Guarded migrations.** `scripts/migrate.py` replaces the entrypoint's bare
    `alembic upgrade head` and backs `make migrate`.
    - A Postgres advisory lock serialises concurrent boots; the second process
      finds head and does nothing.
    - A database at a revision this build does not contain is refused with
      exit 2, naming both revisions. Alembic raises `CommandError` for an
      unknown revision rather than returning None, which the first version
      missed and exited 1 on.
    - `SIMUFISH_MIGRATE_ON_BOOT=false` leaves migrations to a release step.
    - `--check` exits 1 when migrations are pending.
  - **`make demo`** brings the stack up, seeds the two demo scenarios
    (`scripts/seed.py`, unchanged) and imports every `demo/*.json` bundle with
    `--skip-existing`. The image now carries `demo/`.
  - **Run bundles** (`BundleService`, `scripts/bundle.py`,
    `GET /runs/{id}/bundle`, `POST /runs/bundles`). Contents:
    - every row of the 16 run-owned tables, plus `memory_links`;
    - the run's world and scenario (inserted only if missing);
    - LangGraph's checkpoints for `simulation:{id}`.

    Behaviour:
    - The format is the database's own rows, tied to a schema revision; a
      mismatch is refused, not translated.
    - Exports are ordered by primary key, so the same run always yields the
      same file.
    - Only settled runs (completed, stopped, cancelled, paused) travel: a
      running run has no consistent snapshot, and importing one would make
      `resume_interrupted` launch it.
    - Imports are untrusted: tables, columns, run ownership, checkpoint
      thread and status are validated before one transaction writes
      anything. An existing run is a 409.
    - Found live: checkpoint `jsonb` columns read back as dicts but must be
      sent as JSON text with an explicit cast.

    Size: a 101-round run is 19 MB with checkpoints (7.7 MB of them) or 11.8 MB
    without (`?checkpoints=false`). Per-round snapshots and receipts are most
    of it.
  - **Log hygiene.**
    - `app/core/redaction.py` now holds the credential patterns, shared by
      `scrub_secrets` and a new structlog processor. The processor runs last,
      after traceback formatting. It masks fields named like credentials
      (anchored, so `tokens` and `token_usage` counts survive) and
      credential-shaped text: provider keys, bearer tokens, DSN passwords.
    - `sample_payloads(rate)`, innermost in the app's pipeline, logs a
      truncated sample of the scrubbed prompts and replies;
      `SIMUFISH_LOG_PAYLOAD_SAMPLE_RATE` defaults to 0.
    - Run workers no longer inherit the launching request's log context.
      Before, every line of a run claimed that request's id, method and path.
      They now log `request_id=run:<id>` with `launched_by=<request id>`.
  - **Graceful shutdown.**
    - `RunService.close(grace=...)` sets a draining flag: each running run's
      next gate pauses it with the new reason `shutdown`. The graph
      interrupts at a node boundary, so its state is checkpointed and nothing
      is half-done. The user's intent stays `running`.
    - After the grace period (20 s, within uvicorn's 25 s and Compose's new
      30 s `stop_grace_period`), stragglers are cancelled and resume from
      their last node's checkpoint.
    - `resume_interrupted()` relaunches shutdown-paused runs, and runs a crash
      left `running` or `finalizing`, but never user-paused ones. It runs on
      boot when `SIMUFISH_RESUME_RUNS_ON_BOOT` is set (off by default so tests
      and scripts never resume someone's run; Compose turns it on).
- Verified live:
  - **SIGTERM to a real uvicorn mid-run** (stub models): drained in about 1 s;
    the run was `paused/shutdown` at round 77 with intent `running`. On
    restart it resumed and reached round 101.
  - **Worker log context:** all 206 worker lines carried the run's id and
    `launched_by`, and none the request path.
  - **API bundle round trip:** the run was exported, deleted (404), imported
    (201 in 0.4 s) and re-exported identical; a re-import was a 409.
  - **In the container:** the guarded migration ran on boot,
    `sample_payloads` sits last in the startup middleware list, the import
    loop is idempotent, and a stop takes 1 s.

  `make demo` itself could not build: Docker Desktop could not reach the
  registries that day (`[~]`).
- Tests (22 new):
  - shutdown pauses at a checkpoint and resumes on boot; a drain timeout
    cancels and resumes from the last checkpoint; boot leaves user-paused runs
    alone;
  - bundle round trip, conflict, six kinds of tampering rejected with nothing
    written, schema mismatch, and no export of a running run;
  - redaction of fields and of text in tracebacks; payload sampling and
    truncation;
  - the migration guards.
- 14.0 marked complete by the user.
- 14.1 performance pass. New `make profile-run` (`scripts/profile_run.py`)
  profiles one full managed run where everything is real except the language
  models (in-process stubs: no quota, and provider waits would hide our own
  cost). The persona stub posts on credible evidence, so retrieval searches a
  growing memory. It records:
  - round latency (p50, p95, series);
  - every SQL statement through the app engine, grouped by shape, per round;
  - event-loop stalls from a 10 ms heartbeat, with `--debug-asyncio` to name
    them;
  - GC pauses and RSS;
  - `EXPLAIN (ANALYZE, BUFFERS)` after `ANALYZE` for the costliest SELECTs,
    re-planned with `enable_seqscan = off` to ask whether an index would serve
    them at scale.
- Fixed, all found by the profile:
  - **Every round re-read the run's whole history, three times.** The `plan`,
    `propose` and `deliver` nodes each called `RunService.report()`, which
    loads and validates every past round's snapshot. They need the last one to
    three. `ExecutionRepository.recent(limit)` reads only the tail. Before, a
    60-round run's last ten rounds averaged 2× its first ten.
  - **The ledger was summed in Python twice a round** (`TokenUsage.of(entries_for_run(...))`,
    every row of a ledger that grows each round). `LedgerSink.usage_for_run`
    sums in one aggregate query. The halting spend check uses the existing
    `billable_tokens_for_run`.
  - **Balances were written one row per statement**: 40 UPDATEs a round, now
    one ORM bulk UPDATE by primary key.
- Result at 60 rounds:
  - p95 round latency 307 → 187 ms; wall time 12.8 → 7.7 s;
  - statements per round 195 → 131; SQL time 5.07 → 3.07 s;
  - the first-to-last-ten-rounds growth fell from 2.0× to 1.25×.

  At 150 rounds the mean levels off at about 150–170 ms and RSS ends below its
  start. Python heap growth over 40 rounds is 1.2 MB in tracemalloc; the RSS
  steps are native (onnxruntime and the allocator).
- Checked and left alone:
  - **Indexes.** No index was missing: every hot shape has a usable index once
    sequential scans are disabled, and executes in microseconds. What remains
    is round trips.
  - **Event loop.** Embedding and rerank were already in `asyncio.to_thread`.
    Over 150 rounds, 2 of 3,139 heartbeats were over 50 ms, one coinciding with
    a 52 ms gen-2 GC.
  - **`gc.freeze()`.** Tried and rejected: it shortened GC pauses but not the
    stalls, and raised peak RSS to 681 MB.
  - **Repeated run and ownership loads** (about 15 primary-key reads a round).
    Kept deliberately for pause, resume and cancel safety.
- Results: `docs/results/performance-2026-12-10.md` plus three raw JSON files.
- New tests: `usage_for_run` matches the Python rollup (calls, billable, cache
  hits, estimated); `recent(n)` equals the tail of the full trace.

### Phase 13 — Frontend assembly
- 13.4 completes the demo path: run → compare → report → chat. The comparison
  backend (paired groups, A-vs-A noise bands, divergence detection) existed, but
  nothing could create a paired group from the browser. Building a create-run
  body by hand risks changing an undeclared setting and having the pairing
  rejected. New `POST /runs/repeats/{group_id}/pair` (`RepeatService.pair`)
  re-registers the control's exact run, halting, scheduler and options. It
  merges in the questions asked and declares exactly the ones that changed, at
  RFC 6901 pointers. `create` still diffs the full captured config. No
  questions makes a baseline calibration; pairing with a paired group is a 409;
  an unknown agent is a 422. `RunService.blueprint()` exposes what a run was
  registered with.
- Frontend:
  - **`/compare`**: launch treatment and calibration together from a control
    (an agent plus a question), then follow three condition cards that poll
    until done. Above the tabs is a divergence callout: verdict, onset and
    confirmation rounds, sustained metrics, breaches, onset receipts and the
    caveat. Tabs:
    - a delta chart: the mean paired delta as a line, the calibration's band as
      a range area, points outside the band marked. Only metrics that moved are
      listed by default; 52 balance metrics made the picker unreadable;
    - side-by-side control and treatment feeds per seed, reusing `RunFeed`.

    A comparison report button sits below the tabs.
  - **Report page**: the server's Markdown through react-markdown (new
    dependency, raw HTML not rendered), with in-app citation links and badges
    for claim kinds. Also a groundedness badge, Claims and Verification audit
    tabs, and per-claim "Ask {actor} about this →" links at the claim's round.
  - **Interview**: still assistant-ui. It defaults to the run's final round or
    `?round=` from a report. Citations are badges that open the memory carried
    in the reply. Abstentions are badged.
  - Run pages link to Compare conditions and can generate a report once
    complete; the sidebar gains Compare. Added shadcn `alert`.
- Found in the browser:
  - The verdict callout first said "every delta stayed inside the band" for a
    run that left the band at round 5 only. Not sustained, so not divergence,
    but the sentence was false. It now names the isolated breach rounds.
  - shadcn's `Alert` defaults to `role="alert"`; a non-error verdict now uses
    `status`.
  - The probe's own cleanup failed on the paired-group foreign key (children
    must go first).
- Verification used the probe app: the real app, database, run, deliberation,
  broadcast and memory services, and real verification. Stub models: the
  persona waits when asked to "stay silent", the Analyst queries then claims,
  the critic grades speculation as partial, and the interview cites its top
  memory. No quota. Clicked through:
  - launching from a run page;
  - a 5-round comparison with an isolated breach;
  - a 12-round comparison confirmed at round 6 on `balance:voice:attention`;
  - feeds switching seeds;
  - a stored verified report (groundedness 0.417, 5/12), a citation to its
    event, and the report → interview link at round 1;
  - a cited answer opening its memory, and an abstention at round 0;
  - a 40-round run followed live with no console errors.

  Lighthouse was not run (`[~]`).
- Gate: `make check` **1,901 passed** (1 new: the pair route clones, declares,
  rejects and then detects). `make types-check`, frontend lint and typecheck,
  and the production `--webpack` build pass. The probe's 18 runs, 10 groups,
  report, memories and checkpoints were deleted, and the servers were stopped.
  Phase 13 is `[~]` pending Lighthouse. Next: **Phase 14 — Hardening, deploy &
  showcase**.

- 13.3 adds the inspectors to the run viewer. The decision inspector needed a
  backend change first: what retrieval returned for a turn was never stored, only
  what the model cited. `AgentDeliberation.retrieved` now records every
  retrieved memory in rank order: ID, score, the retriever's score components
  (relevance, recency, importance, social, decay, redundancy, source score) and
  whether it was citable. It defaults to empty, so older checkpoints and streams
  still load.
- New read-only routes under `/runs/{id}/agents/{agent}`:
  - an agent snapshot with the profile, core memory, beliefs, memory count,
    retrieval mode, and the weights the agent deliberates with (traits, then the
    run's persona controls);
  - `/memories`, paged on the server and filterable by kind, closed memories
    included;
  - `POST /retrieval-preview`, which runs the agents' own `recall()` with chosen
    weights.

  None of them record access or decay anything.
- Frontend:
  - an agent strip and clickable names in the feed open an **agent drawer**
    with Profile, Core & beliefs, Memories and Retrieval tabs. Memories use
    shadcn's data-table pattern with manual pagination;
  - each action row opens a **decision drawer**: rationale, proposal fields,
    rejected attempts, then the retrieved memories marked cited, offered but not
    cited, or below the evidence threshold, each with its text and score parts;
  - the Retrieval tab has five weight **sliders** that re-run the preview on
    release, showing ▲/▼ rank shifts against the agent's own weights.

  Added shadcn `slider` and `@tanstack/react-table` (pinned to v8, the version
  shadcn's data-table pattern targets; npm picked v9 by default).
- Found in the browser:
  - The agent route built the inspection service without the embedder, so it
    reported degraded retrieval while hybrid was running. It now takes the
    embedder dependency, and a test pins it.
  - Base UI focused the drawer's first content button and opened it scrolled
    past the rationale. The sheet title now takes initial focus.
  - Base UI labels a slider's group, not its range input, so the inputs were
    unnamed. Each slider is now wrapped in a `<label>`.
  - RRF and reranker source scores printed as 0.00; small values now show
    significant figures.
- Verification used the real app, database, deliberation, broadcast and memory
  services with the local embedder and reranker. Providers were stubbed, and the
  stub persona cites the first credible tag from its own prompt; no quota was
  spent. Verified:
  - decisions with cited, offered and below-threshold memories;
  - core memory and beliefs, empty and populated (seeded directly);
  - 16 memories paged through two server requests;
  - slider re-ranking and as-of filtering;
  - access and decay state unchanged after 22 previews.

  The mid-round decision message is verified by mechanism only (the endpoint
  answers 422 past the committed horizon). Stub rounds finish too fast to open
  one live.
- Gate: `make check` **1,900 passed** (5 new tests; the deliberation integration
  test now also asserts per-agent retrieved sets). `make types-check`, frontend
  lint and typecheck, and the production `--webpack` build pass. The probe's 5
  runs and all their rows and checkpoints were deleted, and the servers were
  stopped. Next: **13.4 Comparison, report & chat**.

- 13.2 adds the run viewer at `/runs/{id}`; the old run page is now
  `/runs/{id}/config`. A world page launches runs with a seed, round count and
  paired repeats. Carry-memory is off by default and shows the A/B warning while
  ticked, and inherited-memory runs carry a banner. The page holds one
  `EventSource` that replays from the start and dedupes by sequence, batching
  renders every 50 ms. Every other view is derived from those records:
  - a `GroupedVirtuoso` feed with sticky "Round N · k scheduled" headers, and
    links from each event to the event inspector;
  - shadcn/recharts metrics (accepted, rejected, failed) and a round timeline
    with belief and rejection markers;
  - a token/call badge with notional cost from `/cost`;
  - run status, refetched once per round boundary.
- Pause and resume emit no stream record, so the status query polls once a
  second only while a requested control has not yet landed.
- The stream route now declares `text/event-stream` with a `StreamRecord` body
  and its 204 reconnect response. Before, it declared JSON with an empty schema.
  Stream types are now generated, and a new test pins that contract.
- Found in the browser, not by lint or types:
  - In grouped mode, `computeItemKey` receives the flat index, headers included,
    so keying by row index crashed the page. Keys are now built from that flat
    layout.
  - Smooth follow-output fell behind batched rows of varying height and left the
    view about 400 px short; it now follows instantly.
  - The stock theme's chart colours are greys, so rejections use the
    destructive token and failed turns are dashed.
- Verification ran the real app, database, stream and checkpointer behind a
  throwaway scratch server. Deliberation was scripted and providers were stubbed,
  as in `make audit`'s scripted mode, with rounds slowed to 2.5 s; no quota was
  spent. Verified in the browser:
  - backfill, and live rounds;
  - follow-output pinned at the bottom, without pulling back a reader who
    scrolled up;
  - pause, resume and cancel;
  - the climbing cost badge and paired-repeat links;
  - the carry-memory warning on the form.

  Not verified live (`[~]` in the roadmap, each with the command to check it):
  - the inherited-memory banner, because the scripted service rightly refuses
    `carry_memory` without the semantic lifecycle;
  - a dropped-connection reconnect;
  - belief markers, because the scripted run produced no `belief_changed`.
- Gate: `make check` **1,895 passed** (1 new test). `make types-check`, frontend
  lint and typecheck, and the production `--webpack` build all pass. The probe's
  runs, groups, stream rows, checkpoints and test world were deleted (counts back
  to 0), and the servers were stopped. Next: **13.3 Inspectors**.

- 13.0 is marked complete by the user. Its setup gaps were closed together with
  13.1. `make types` now generates the frontend types from the app factory's
  OpenAPI schema (`scripts/export_openapi.py`), with no running API or database.
  The output is byte-identical to the live `/openapi.json` types. The export keeps
  FastAPI's key order, because sorting reorders every generated type.
  `make types-check` fails when `platform/types/api.d.ts` is stale.
- Assembled from shadcn: `sidebar` (with its sheet/tooltip/separator primitives
  and `use-mobile` hook) and `chart` (recharts, for 13.2). The CLI's unused
  `dropdown-menu` was deleted. The generated `use-mobile` hook was rewritten with
  `useSyncExternalStore` to satisfy the React lint rule. TanStack Table waits for
  13.3's server-paged tables. Stock theme variables, dark by default plus a toggle.
  Geist now defines `--font-sans`, the variable the theme reads; the cyclic mapping
  had left every page in a serif fallback.
- 13.1 wraps every page in a collapsible sidebar shell with route-aware active
  state. The pathname is read inside `<Suspense>`, since Next 16 refuses to
  prerender `usePathname()` outside one. A new `/scenarios/{id}` page lists
  approved world versions and starts builds; scenario titles link to it, and world
  pages link back. A read-only React Flow graph, laid out by dagre left to right,
  appears on the draft-review and world pages. Edge width follows strength;
  relationships with a missing endpoint are counted, never drawn. Phase 4's tables,
  inline edit and Approve are unchanged. Added `@xyflow/react` and `@dagrejs/dagre`.
- Finding: Tailwind is wired only as a Turbopack loader. The `--webpack` fallback
  build used in this sandbox (Turbopack cannot bind its build port here) compiles
  but ships unprocessed Tailwind CSS. Earlier "production webpack build" gates prove
  compilation, not styling. Visual checks used the Turbopack dev server; Docker's
  `npm run build` uses Turbopack. No build configuration was changed.
- The new export test first failed an unrelated router logging test in the full
  suite. `create_app()` reconfigured structlog with logger caching, and loggers
  cached under it escape `capture_logs`. The test now restores structlog's prior
  configuration.
- Gate: `make check` **1,894 passed, no skips** (2 new tests); `make types-check`,
  frontend lint/typecheck, production `--webpack` build and changed-file hooks
  pass. Browser checks against the existing dev database: shell, active nav,
  scenario → world versions, world and draft graphs, editable review tables, and
  the light/dark toggle. No data was created. The verification API/web servers,
  database and Docker were stopped. Next: **13.2 Run viewer**.

- 12.5 adds a replay-only report/chat quality gate: twenty generated report
  claims through the production Analyst graph and independent Groq Critic, plus
  fifteen production-service interviews using fresh PostgreSQL memory retrieval.
  All five unanswerable probes have available distractor memories; provider
  failures and parser/safety fallbacks cannot count as successful model refusals.
- Codex manually inspected all 35 outputs against their sources, with explicit
  provenance and individual rationales bound to exact evidence/model/prompt/output
  fingerprints. This is not independent human review. Results: report support
  20/20, Critic support 20/20, invalid citation cases 0, answerable accuracy 9/10
  and abstention 5/5. One unsupported announcement verb stays labelled incorrect.
- The evaluation pins generation to Gemini Flash Lite without changing production
  routing. Fifty-six successful responses are recorded; rate-limited recording
  resumed missing keys conservatively without discarding successful answers.
  `make record-grounding` never refreshes reviews automatically.
- `make eval-grounding` fails on missing infrastructure, skipped probes, absent
  recordings, stale reviews, citation violations or failed quality floors. CI runs
  it explicitly and uploads evidence. Negative controls prevent denominator
  washing, blanket abstention, fallback inflation, leaked answers and stale labels.
  The full live-simulation Critic and timeline navigation exits remain open.

- Gate: `make check` **1,892 passed, no skips** (18 new tests);
  `make eval-grounding`, ordinary/strict typing, import contracts and changed-file
  hooks pass. An unavailable-database control exits nonzero. Test fixtures clean
  up inputs, and the database started for verification was stopped. The recorded
  nonrecipient refusal closes the DM-abstention exit; the remaining two phase
  exits stay explicitly open.

- 12.4 adds per-agent historical interviews and a scoped memory-citation API.
  The server validates roster membership and observed round bounds, then retrieves
  only that run/agent namespace with creation and validity time filters. Hybrid
  retrieval reuses the memory pipeline; disabled embeddings explicitly use recent
  memories. Reads do not revise beliefs or update memory access counts.
- A bounded structured answer uses the existing `report` model route and shared
  LLM pipeline, with no world context or conversation history as evidence.
  Answers must cite retrieved, owned, historically available memory IDs using
  matching `[m:UUID]` markers. Forged, missing or mismatched citations, malformed
  output and truncation produce abstention; replay cache misses remain explicit.
- The assistant-ui interview page selects a fixed historical round, resets when
  its scope changes, and opens cited original memories inline. Run configuration
  links to its agents. Provider calls stay on the backend.
- A single live Gemini control returned HTTP 503 and safely abstained; its failure
  outcome is recorded in `docs/results/interrogation-live-control.json`. This
  verifies safe failure, not live semantic answer quality or the 12.5 benchmark.

- Gate: `make check` **1,874 passed, no skips** (12 new real-Postgres/API
  checks); frontend lint/typecheck, production webpack build, changed-file hooks
  and browser answer/citation/historical-abstention checks pass. Owned fixture
  rows/checkpoints were removed and verification API/web/database stopped.

- 12.3 adds authoritative citation checks before semantic judgment: run-scoped
  event IDs, observed/claim time bounds, actor and named-subject consistency, and
  actual control/treatment membership for counterfactual claims. Invalid claims
  are dropped before any Critic call.
- The Critic has its own task (existing Groq GPT-OSS model; the Analyst defaults
  to Gemini). Actual generator models are recorded per section. Their families
  are excluded before candidate cache lookup, middleware and failover, and the
  returned Critic family is checked again. Missing provenance, unavailable models,
  malformed/truncated output and same-family replies cannot become approvals.
- Supported claims stay; partial claims become visibly badged speculation;
  unsupported or unreviewed claims are omitted from published sections. Every
  original claim, receipt snapshot, verdict, reason and disposition remains in the
  audit. Groundedness uses supported / all submitted claims, including dropped
  claims; incomplete and empty reports have no numerical score.
- Migration 0024 and an insert-only repository persist original drafts, filtered
  reports and scores. Re-verifying a filtered result or storing an audit missing
  original claims is rejected. Report generation verifies/stores by default;
  `draft_only` preserves the unverified path. Stored reports reload without model
  calls and have a small UI with score, speculation badges, audit and citations.
- One live Groq Critic call classified a constructed inference over a scripted
  wait receipt as `partially`, explaining that waiting does not establish weaker
  investment appetite (`docs/results/report-critic-live-control.json`). This is
  one smoke control, not a live-simulation evaluation or a groundedness benchmark.
- Gate: `make check` **1,862 passed, no skips** (22 new tests); changed-file hooks
  and frontend lint/typecheck pass. The production webpack build and browser
  score/badge/audit/citation checks pass. Owned probe rows, reports and checkpoints
  were removed, and API/web/database started for verification were stopped.
  Full live-simulation and hand-checked evaluation exits remain explicitly open.

- 12.2 adds a versioned, typed report with all six PRD sections. Every claim has
  text, event citations, finite confidence, kind, round and optional actor metadata.
  Empty sections require an explicit abstention. JSON validation does not assert
  citation support: reports remain unverified with no groundedness score.
- `AnalystService.report` uses the bounded section graph with a structured-output
  prompt while preserving the 12.1 prose-draft interface. Tool evidence supplies
  run/event link provenance; model-generated URLs are never used. A regression
  check fixes nested evidence JSON and output examples being collapsed by
  template brace unescaping.
- Deterministic Markdown labels facts, inferences and speculation, escapes model
  text, and links only uniquely resolved observed event IDs. Missing or ambiguous
  sources stay visibly unresolved. The API returns typed JSON and Markdown; a
  small frontend citation page fetches the committed event in the referenced run,
  with loading, missing-event and error states. Generated OpenAPI types are updated.
- Verification and the Critic remain 12.3; full report-page assembly remains Phase
  13. No groundedness or live-model evaluation claim is made by this checkpoint.
- Gate: `make check` **1,840 passed, no skips** (28 new tests); changed-file hooks
  pass, including the pinned Ruff hook. Frontend lint/typecheck and production
  build with `--webpack` pass. Turbopack cannot bind its build port in this
  environment; the project build default is unchanged. Browser verification
  displayed the exact committed event and the missing-event error. The owned
  probe group/run/checkpoints were removed, and verification services stopped.

- 12.0 is complete by the user's confirmation. The phase note records citation
  existence versus support, cheap validation before semantic judgment, and
  measurable abstention without rewarding blanket refusal.
- 12.1 adds a read-only Analyst service with five typed tools over committed
  events, metric series, action receipts, scoped memory text search and calibrated
  divergence. The caller fixes the run and observed horizon; comparison membership
  is checked and historical reads cannot expose a future cohort result.
- LangGraph `Send` dispatches independent report-section evidence loops, with
  deferred fan-in preserving section order. Each section has its own hard tool
  budget and bounded model requests; paginated results retain IDs and provenance.
  Memory inspection does not mutate retrieval bookkeeping. Invalid outputs,
  truncation and exhaustion remain visible; cache misses propagate.
- Results are explicitly unverified drafts. The final claim contract, Critic,
  renderer, interrogation and live grounding evaluation remain later checkpoints.
- Gate: `make check` **1,812 passed, no skips** (24 new tests), with lint,
  ordinary/strict mypy and import contracts green. Real Postgres checks cover
  committed receipts, pagination, memory scope/time/literal-search behavior,
  non-mutating inspection and calibrated divergence witnesses from both sides.
  Controlled model replies exercise adaptive tools, parallel fan-out, independent
  budgets and explicit degraded outcomes. No live groundedness claim is made.

### Local development — complete Docker stack
- `docker compose up --build` now builds and connects Postgres, FastAPI and
  Next.js. `make up` starts the same complete stack and waits for health checks;
  `make db` retains the database-only workflow for host development and tests.
- The API waits for healthy Postgres and applies Alembic and checkpoint migrations
  before serving. Container database URLs use `db:5432`; browser API requests use
  `localhost:8000`. Backend credentials stay out of frontend images/build context.
  Model files persist in their own cache volume, and host Ollama/Langfuse addresses
  are mapped separately from ordinary host-development settings.
- Added locked backend/frontend images with non-root runtimes and Next standalone
  output. A run-config route loading boundary fixes its production prerender
  failure. Empty environment values now put comments on separate lines so Compose
  and the host dotenv parser agree. Existing populated local `.env` values are
  preserved. README and developer commands document both workflows.
- Verified both Docker image builds and all three container health checks, frontend
  HTTP delivery, browser-origin CORS, internal frontend-to-API networking and a
  temporary API/database create/read/delete round-trip. Probe data was removed.
  `make check`: **1,788 passed, no skips**; frontend lint/typecheck and changed-file
  hooks pass. The verification API/web containers were stopped afterward; the
  pre-existing database was left running. Nothing committed or pushed.


### Phase 11 — Robustness and comparison
- 11.5 adds `make sweep` and saved one-lever sensitivity plans, with four ordered
  values and two paired repeats by default. Plans require the baseline value,
  finite bounded inputs and a fixed horizon. Registration rejects unintended
  config differences; groups share seeds and frozen initial semantic knowledge.
  - Reports retain all samples/config hashes, means, observed ranges, sample SD,
    matched baseline deltas and action/event/memory witnesses. Incomplete or failed
    runs, missing metrics and mismatched plans cannot produce qualified curves.
    A structural zero is allowed only within an actually observed round.
  - The controlled price curve measures seller balances 110/120/100/100 at
    prices 5/10/15/20. Relevance factors 0.8/1.0/1.1/1.2 yield 120/120/120/100.
    Actual scoped hybrid retrieval and composite scoring change the top memory
    from BUY to AVOID at 1.2; a fixed decision rule maps that ranking to purchases.
    Synthetic embeddings, fixed memories and scripted decisions are explicit.
    This is a mechanism demonstration, not live-model or population evidence.
  - Markdown/JSON/plan exports and a matplotlib SVG publish 16 runs × four rounds.
    The plotting helper uses an optional isolated dependency; the app dependency
    set is unchanged. The CLI supports reviewed live plans, durable cohort
    journals, resume, and recorded analysis with the original backend scope.
  - Successful scripted probes delete only their own groups/rows/checkpoints;
    children are removed before the baseline even when it is not the first point.
    Live cohorts remain inspectable. The phase note documents reproduction and
    limits. All implementation checkpoints in Phase 11 are complete; its index
    stays partial for the explicitly unmeasured live robustness check. 12.0 Learn
    is next. Nothing is committed or pushed.
  - Gate: **`make check`: 1,788 passed, no skips** (21 new tests). Strict mypy
    on domain/memory and the sensitivity service and frontend lint/typecheck pass.
    Export means, paired deltas, seed coverage, config/fixture hashes, Markdown
    and artifact sizes are verified; all eight probe groups and 16 run threads
    are removed. The SVG was rendered and visually checked.

- 11.4 adds per-run persona controls and `make audit` for a reproducible
  18-setting robustness matrix: three schedulers, three prompt paraphrases,
  individual retrieval coefficients ±20%, and token/content verbosity caps.
  - Controls are saved in options, effective mechanisms and provenance. Persona
    generation and structured repair use the selected prompt files; default
    prompt bytes and legacy replay keys stay unchanged.
  - Each setting has separate control, calibration, held-out A-vs-A and treatment
    groups with matched seeds. Initial semantic knowledge is frozen across the
    entire audit. Inputs and exact intervention declarations are checked before
    model work. Independent calibration and clean complete receipts are required.
  - Claims are robust only with every seed across the complete clean matrix.
    Measured counterexamples yield artifact; missing coverage, unstable baselines,
    unknown metrics and incomplete runs cannot manufacture that label.
  - The default scripted audit ran **216 runs × six rounds** on actual Postgres
    and graphs. Terminal Product price rises by 10.00 in all 54 treatment repeats.
    The round-2 first-price-change claim is an artifact: two random-policy seeds
    first change price in round 4. The dated Markdown/JSON exports include the
    exact plan, reference config, 216 condition hashes and counterexample event IDs.
    These are controlled mechanism results; live-model robustness is unmeasured.
  - The CLI supports reviewed live plans, durable cohort journals, resume and
    read-only analysis without new model calls. Live cohorts are retained;
    successful scripted probes clean up only their own rows and checkpoints.
  - Gate: **`make check`: 1,767 passed, no skips** (27 new tests). Strict mypy
    passes on domain/memory and the audit service; frontend lint/typecheck pass
    with regenerated API types. No provider calls, commits or pushes. 11.4 is
    ticked; 11.5 remains next and the live evidence gap remains explicit.

- 11.3 adds calibrated divergence reports at
  `GET /runs/repeats/{group_id}/divergence?baseline_group_id=...`.
  - A separate, complete A-vs-A calibration must share the target's control
    group. Existing provenance, intervention and memory-manifest checks remain
    authoritative. Self-calibration, incomplete/failed data and unrelated controls
    reject. Missing rounds are not zeros.
  - Reports include scaled vector distance, per-coordinate bounds/breaches, and
    the earliest onset confirmed by the same metric/direction for two consecutive
    rounds. Inclusive boundaries, isolated spikes and direction reversals do not fire.
  - Actual actions/events from both sides and every seed at onset/confirmation
    supply trace context, with run-qualified IDs and config hashes. Responses
    carry the validity caveat; this is descriptive evidence, not a causal claim.
  - A held-out A-vs-A regression produces no divergence. A referee-resolved price
    intervention starts at round 2 and confirms at 3. The 12-run scripted export
    in `docs/results/divergence-scripted.json` includes 165 calibration bands
    and 12 evidence records. No live provider call was made; probe data was removed.
  - Gate: **`make check`: 1,740 passed, no skips** (13 new tests). Strict mypy
    passes on the detector contract and service; frontend lint/typecheck pass with
    regenerated OpenAPI types. Export consistency is checked. Temporary probe
    rows/checkpoints were removed and the database stopped. 11.3 and the scoped
    A-vs-A exit are ticked; 11.4 is next. No live provider calls or commits.
- 11.2 adds durable repeat groups to `POST /runs` (default three, bounded 1–10),
  returning the first run report, group ID and every member ID. `paired_with`
  reuses a condition's seeds and validates exact intervention declarations.
  - Group/member registration is atomic in migration `0023`. Repeated personas
    use seeds independent of storage UUIDs; existing single-run recordings keep
    their original scheme. Actual persona-request pairing is checked.
  - One frozen world-semantic snapshot feeds every carry-enabled member and
    paired condition. Later learning cannot contaminate repeats; provenance and
    prepared manifests retain owner/source identity and are checked for agreement.
  - Group results report per-round means, sample standard deviations, ranges,
    actual/expected counts and matched B−A deltas. Only complete, clean A-vs-A
    pairs publish descriptive noise bands; missing rounds are never imputed.
    Reports include the validity caveat and cache mode.
  - A scripted six-run/two-round Postgres baseline publishes 110 zero noise bands
    in `docs/results/repeats-aa-scripted.json`. This is a mechanism check, with
    no live provider calls or scientific robustness claim. Probe data was removed.
  - Gate: **`make check`: 1,727 passed, no skips** (16 new tests). Strict mypy
    passes on domain/memory and the repeat service/repository; frontend lint/typecheck
    pass with regenerated OpenAPI types. Migration `0023` is applied locally.
    Probe data/checkpoints were removed and the database stopped. 11.2 is ticked;
    11.3 is next. No live provider calls or commits were made.
- 11.0 is complete at the user's request. 11.1 saves a canonical, versioned
  `RunConfig` and SHA-256 identity at registration (migration `0022`). It records
  world/setup, model routes and sampling support, prompt hashes, actual persona
  temperatures/retrieval weights, seeds, scheduler, memory toggles and runtime policy.
  - Saved provenance and exact JSON Pointer diffs are available through the API
    and `/runs/{id}` UI. Comparison validation rejects every undeclared change,
    broad parent/wildcard declarations and declarations of unchanged fields.
  - Runtime drift pauses before provider calls. Restore the original policy to
    resume, or cancel; historical runs retain unknown provenance rather than
    receiving fabricated snapshots. Hash/payload mismatches fail closed.
  - Configuration identity does not establish paired randomness or matched
    semantic imports; the phase note records these requirements for 11.2.
  - Gate: **`make check`: 1,711 passed, no skips** (19 new tests). Strict mypy
    passes on provenance contracts/capture/repository; frontend lint/typecheck pass.
    Real browser checks displayed the saved hash and round-limit diff, rejected
    an undeclared intervention and accepted its exact path. Migration `0022` is
    applied locally. Temporary probe rows and API/web servers were cleaned up;
    the database was stopped. 11.1 is ticked; 11.2 is next. No provider calls or commits.

### Phase 10 — Simulation loop
- 10.7 wires managed run creation, inspection and pause/resume/cancel endpoints
  to the application pipeline, scoped persona memory and durable round graph.
  `carry_memory` defaults off and is frozen with run options in migration `0021`.
  - Synchronous checkpoints persist typed proposals before resolution; committed
    snapshots and delivery receipts make node replay safe. Pause uses LangGraph
    interrupts at safe gates, resume uses `Command`, and cancellation cleans up
    active work while preserving committed partial traces. Pauses keep SSE open.
  - A dedicated session advisory lock enforces one worker per managed run without
    consuming the application pool. Lock loss cancels its owner; managed writes
    require that capability. A fresh owner can reclaim an orphaned memory delivery
    immediately. Cross-worker resume handoffs cannot lose a control request.
  - Existing semantic prepare/finish hooks and core-memory reads are composed with
    the actual persona path. Imports remain private, cited and opt-in. Missing
    embeddings explicitly degrade to scoped recency retrieval. A finalization
    seal prevents late cancellation from invalidating published learning provenance.
  - Real `SIGKILL` tests cover round 7 after delivery acknowledgement and after
    memory commit before acknowledgement. Recovery matches an uninterrupted
    15-round run at event-ID/payload, balance and memory-dedupe level. Ownership
    backend termination, concurrent persona runs under a contended priority queue,
    API controls, cancellation, carry-over and finalization recovery are checked.
    Models are scripted; live 16-agent/free-tier and product-UI timing exits remain
    unverified. No live provider call or commit was made.
  - Gate: **`make check`: 1,692 passed, no skips** (24 new tests). Strict mypy
    passes on control contracts, graph, ownership, repository, manager and persona
    memory. Migration `0021` is applied locally. The database was stopped after
    verification. 10.7 and the ID-level kill/resume exit are ticked; Phase 10 keeps
    its partial status for the live/free-tier and product-UI timing exits.
- 10.6 adds `GET /api/v1/runs/{run_id}/stream` with the eight PRD event types,
  durable reconnect backfill, 15-second comment heartbeats and clean teardown.
  - Migration `0020` stores commit-ordered per-run journal records. World actions,
    events and metrics share the referee/snapshot transaction; belief changes share
    their existing private revision transaction; memory completion and execution
    outcomes publish only with their acknowledgements. Retry keys prevent duplicates.
  - Run-scoped `Last-Event-ID` cursors reject malformed/foreign/future positions
    before streaming. Bounded 128-record pages recover history through a fresh
    service. Terminal cursor reconnects return 204. JSON escaping prevents SSE
    field injection; responses disable cache/proxy buffering.
  - An app-scoped bus coalesces wakeups without payload queues or listener tasks.
    Register-before-read closes the catch-up race; one-second database polling
    covers other workers or missed notifications. Idle clients release pool slots;
    disconnect/cancellation/shutdown unregister subscribers.
  - Three actual native EventSource browser tabs received identical 23-event traces
    from one two-round run. Subscriptions returned 3 → 0, server tasks 9 → 3, and
    pool checkouts 0. Probe tabs/server/data were cleaned up. Scripted models only;
    product-UI latency, interactive control and kill/resume remain unverified.
  - Gate: **`make check`: 1,668 passed, no skips** (24 new tests). Strict mypy
    passes on stream contracts, bus, repository and service. Migration `0020` is
    applied locally. No live provider calls or commits were made; 10.7 is next.
- 10.5 adds a service executor joining scheduler, deliberation, referee snapshots
  and memory delivery, carrying selection/action history between rounds.
  - Stop on the round limit, three stable metric observations, budget exhaustion
    or strictly more than 20% failed selected turns. Error-budget violations pause
    for inspection; exactly 20% continues. Convergence checks individual economic
    state and per-round activity, bounds total window drift and requires whole-roster
    coverage with no failures, avoiding convergence caused by cooldown-only rounds.
  - Migration `0019` persists execution policy and stop outcome. JSON reports reuse
    committed round receipts and include initial/final state, typed turn failures,
    pending memory delivery and persistent-ledger usage, including zero-round stops.
    Fresh executors return a stopped report, refuse changed policies and reject a
    second running executor. Streaming and interactive recovery remain 10.6–10.7.
  - Importance scoring and reconciliation now propagate budget/recording errors
    while retaining ordinary provider fallbacks. Budget/error batch signals commit
    safe outcomes without starting memory calls.
    Exhaustion during memory scoring preserves committed events and leaves delivery
    pending. Other delivery failures pause with safe error codes. Missing recordings
    and cancellation propagate. Already-admitted calls can overshoot the router's
    recorded-spend threshold; successful round completion checks it again before
    starting another round. This does not claim an exact provider-token reservation.
  - Unit and real Postgres tests cover threshold boundaries, convergence drift and
    roster coverage, history propagation, immutable stop replay, concurrent ownership,
    cancellation, zero-round traces and tiny budgets through actual persona/router
    and memory-scoring paths with scripted models.
  - Gate: **`make check`: 1,644 passed, no skips** (35 new tests). Strict mypy
    also passes on the halting models, repository, executor, broadcast service and
    memory scoring/reconciliation. Migration `0019` is applied locally. No live
    provider call or commit was made; streaming is next in 10.6.
- 10.4 resolves the collected typed batch and persists its round snapshot in the
  referee's existing transaction: resource effects, events, receipt, active set,
  selection/action history, per-agent outcomes, metrics and directed social exposure
  commit together.
  The shared entity graph and reviewed trust values are not inferred from reach.
  - Metrics use this round's resolutions/audit deltas and previous counters.
    Audience receipts and observer-to-actor exposure counts obey public/private/DM
    visibility; reach counts distinct external viewers rather than repeat views.
  - Migration `0018` adds snapshots and a fenced post-commit memory-delivery lease.
    Only durable referee outcomes enter the existing memory writer. Failed delivery
    remains retryable, blocks later rounds, and never repeats a trade or increments
    reach again. A crash after memory commit can repeat scoring, but source dedupe
    prevents duplicate observation rows; stale lease holders cannot finalize.
  - Completed snapshots freeze ledger usage through memory delivery, with per-round
    deltas, cache/billable distinctions and estimated-call counts. The application's
    persistent ledger survives restart; missing prior history refuses advancement.
    Conflicting batches/schedules and bypassing the snapshot path are refused.
  - Real Postgres checks cover rollback, restart, concurrent retries, lost memory
    acknowledgement, expired leases, cancellation, private rejection outcomes,
    idle rounds and persisted usage. A full deliberation → resolution → memory →
    perception test produces a cited purchase with audience-safe next-round context.
    Migration `0018` was applied locally. No live provider call was made; run-loop
    halting, streaming and controls remain 10.5–10.7.
  - Gate: **`make check`: 1,609 passed, no skips** (26 new tests). Strict
    mypy passes on the snapshot models, repository, broadcast service and referee
    service. Migration `0018` is applied locally; the database was stopped. No
    commit was created.
- 10.3 connects the scheduler and scoped perception to actual persona turns in a
  single-round LangGraph subgraph. `Send` carries only run/round/agent identity;
  each branch builds its own profile, perception, memory capability and admission
  context. Typed proposals fan in once through a deferred collector in selection
  order; no world action or broadcast occurs during deliberation.
  - Perception is checked against persona scope/round and supplied separately from
    the packed core/retrieved evidence. Intent/goal query construction reuses the
    measured retrieval strategy without diluting it with raw feed text. The event
    target catalog includes only the bounded recent visible events.
  - Branch/retrieval failures, provider outages and invalid completions become
    explicit failed `wait` proposals with logged reason codes. Budget exhaustion
    retains its identity through the persona and is collected as a batch signal;
    cache misses and cancellation still propagate. Failure counts are exposed for
    10.5; no halt/error-budget policy is claimed yet.
  - One shared pipeline/router owns admission, with no graph semaphore. Tests
    exercise six simultaneous branches, delayed fan-in, scoped prompts, reducer
    replay/conflicts and checkpoint serialization. Three concurrent six-agent runs
    send 18 calls through the real limiter using a fake clock and scripted models.
    Real Postgres tests use scoped retrieval/core memory and an admitted typed
    purchase; all world balances, inventory and events remain unchanged until the
    later referee step. No migration, new prompt or live provider call is needed.
  - Gate: **`make check`: 1,583 passed, no skips** (20 new tests). Strict
    mypy also passes on the graph, service, result models and persona runtime.
    The database was stopped after verification. No commit was created.
- 10.2 adds audience-safe round-start perception from a run-scoped referee
  snapshot. Public events, DMs and private observations use the existing audience
  rule; the last-action round is inclusive because its outcomes were resolved
  after that agent deliberated. Current/future-round events never enter the feed.
  - Strip inspector payloads and DM recipient lists before constructing context.
    Canonical ordering and visible-ID deduplication make replay stable; mismatched
    run snapshots, unknown agents and inconsistent visible records fail explicitly.
  - Cap the slice at 12 items by default. Keep recent events verbatim and roll all
    older visible events through bounded summary batches, retaining a source
    digest, count and round span. Filter before every compaction; no shared agent
    summaries. Summary failure returns an explicit error without moving history.
    Budget/replay errors propagate unchanged; existing memory compaction keeps its
    prior default behavior. Semantic summaries remain lossy model outputs, with
    source events retained in the append-only run snapshot.
  - Property tests verify complete authorized coverage, boundaries and caps;
    concurrent tests inspect compaction inputs for private-event leakage. A real
    Postgres restart test checks committed DM visibility, snapshot immutability
    and the full pipeline's run/agent ledger attribution using a scripted model.
    No live provider calls or schema changes. Round-graph integration remains 10.3.
  - Gate: **`make check`: 1,563 passed, no skips** (29 new tests). Strict
    mypy also passes on the perception models, service and shared compactor. The
    database was stopped after verification; no commit was created.
- 10.0 learning is complete on the user's instruction; the phase note records
  activation-order tradeoffs, bounded fan-out and the shared event-log substrate.
- 10.1 adds a pure scheduler with a policy protocol and round-robin, salience and
  seeded random implementations. Salience weights event relevance by impatience;
  an oldest-first fairness queue overrides policy preference before starvation.
  Configurations that cannot meet its cadence/capacity bound fail explicitly.
  - Configurable 4–6-agent caps respect the shared persona patience cadence;
    rounds can be underfilled when fewer agents are due. Inputs and outputs are
    serializable, and each selection records its reason, wait and score inputs.
    Random replay depends only on seed, round and canonical IDs, not global RNG
    state. Scheduling leaves input history unchanged for later atomic persistence.
  - Tests cover 100 generated 100-round runs, adversarial salience, all policies,
    cooldown, cap/uniqueness, seed variation, input ordering, restart replay and
    invalid history/configuration. No live model calls or database changes needed.
    Perception and integration with the round loop remain 10.2 onward.
  - Gate: **`make check`: 1,534 passed, no skips**. Strict mypy also passes
    on the scheduler and persona runtime. The test database was stopped; no
    commit was created.

### Phase 9 — Persona agents & the action system
- 9.5 completes the population pilot measurements: 100 paired cases, 100 Gemini
  adherence assessments, ten core-edit comparisons and five framing probes.
  Phase 9 remains partial: the five-round trait smoke exhausted Groq's daily
  quota, and the five-case pilot cannot prove all 45 pairwise differences.
  - Source-aware adherence is **4.86/5**; valid-response waits fall from
    **46.94% to 4.26%** and packed-source shortfalls from **20 to zero**.
    This repairs lost corroboration, not evidence of intrinsic model bias.
    Native/shared-intent clustering ARI rises from −0.056 to 0.366/0.477;
    no pairwise difference survives Holm correction. Thresholds remain unchanged.
  - Seven cores change; one action type changes across ten matched comparisons.
    The unchanged-core control has zero type changes and one payload change;
    there is no established general causal effect. All ten recorded plans pass
    real-Postgres persistence and exactly-once tool/audit replay. Automatic edits
    trim incidental outer whitespace so planned and persisted blocks agree.
  - Preserve the 20/20 constructed judge controls, immutable unusable completions
    and distinct outage histories. Framing has four comparable cases and changes
    no action types; the fifth neutral completion failed and cannot count as a
    framing improvement. Framing remains opt-in.
  - Add comparison-confound guards, amount/rating/target comparisons that ignore
    prose and decimal formatting, and explicit partial-report support that cannot
    verify an unrecorded smoke. Separate planning/judging ledgers retain the costs
    of requests generated alongside quota-throttled persona turns.
  - Gate: **`make check`: 1,512 passed, no skips**. Strict mypy also passes on
    the changed planner, evaluation runner and measurement helpers. The smoke
    remains unverified; this gate verifies code and recorded evidence, not that exit.
- 9.4 generates a seeded, reviewable population before world approval: 16 profiles
  by default (8–64 configurable), all eight archetypes, declared uniform trait
  priors, safe action sets and explicit synthetic starting resources. A bounded
  five-draw loop screens mechanism-trait variance and declared opposing price
  objectives; it fails closed instead of accepting a homogeneous population.
  - Explicit persona-to-canonical-entity bindings initialize directed follows
    strengths. Other relationships remain neutral at 0.5; no role-to-identity or
    reverse-edge inference. Bindings, count and seed are optional build inputs.
  - Extends the existing durable approval interrupt, field-edit merge and audit
    trail to personas. Invalid/homogeneous edits refuse the entire review;
    approved worlds persist the reviewed profiles. World revisions preserve the
    previous roster/version. The shared UI edits names, goals, traits, resources,
    beliefs, actions and trust; API types are regenerated from OpenAPI.
  - Real Postgres verifies restart, review refusal, edits, approval and version
    immutability. Property checks cover 100 seed/size combinations, actual
    resampling and bounded exhaustion. No new provider calls or migrations are
    needed. Phase 4's deferred 16-profile criterion is now complete; behavioral
    distinctiveness/adherence remain 9.5. No commit was created.
  - Gate: **1,457 passed, no skips** (19 new tests); strict mypy on changed
    modules/tests, frontend lint/typecheck, webpack production compile, and a
    styled Turbopack development browser review pass. Turbopack production build
    is unverified here because a worker cannot bind its port in this environment.
- 9.3 adds a deterministic referee and migration `0017`: immutable run manifests,
  per-agent decimal resource balances, durable round receipts and resource audit
  entries. A Postgres run lock serializes each complete decision batch; balances,
  inventory/price state, events and audit entries commit in one transaction.
  Exact committed batches replay without applying effects twice; changed batches
  for the same round fail, and rounds must be contiguous.
  - Typed, fingerprint-bound programs cover budget outflow limits, shared/workforce
    capacity, legal permission/amount/credibility thresholds, diffusion audience
    and public-event caps, and price bounds. Missing code-rule bindings fail
    initialization. Any remaining unassessed rule fails closed for non-wait
    actions; no prose parser or LLM grants numeric permission.
  - Cash (`budget`), attention, inventory and credibility have ledgers; existing
    headcount is retained. Code resolves purchases/churn, investment and fine
    transfers, hiring/poaching, ownership-controlled prices and product launches.
    Communications/decisions produce typed outcome events and quoted costs.
    Buyers pay the authoritative current price; neither a proposal nor a stale
    admission snapshot can supply the execution price. Explicit overhead and
    campaign costs are external consumption, not transfers to invented agents.
  - Fine → price change → other actions → wait is the fixed priority order.
    Ties hash seed/round/actor, independent of batch order, run UUID and model
    wording. Stock losers pay nothing. Event references are frozen at round start;
    public outcomes omit private reasons, memory citations and balance snapshots.
  - Optional Groq narration runs after resolution through LLMPipeline under its
    own registry task. It returns qualitative commentary separately; digits,
    malformed output and provider failures degrade safely. It cannot rewrite a
    receipt, apply an action or enter the database transaction.
  - Validation: **`make check`: 1,438 passed, no skips** (72 added tests); strict
    mypy passes on changed domain, narration, service and repository modules.
    A 1,000-case / 3,000-submission property run has zero failures. Actual Postgres
    tests verify concurrent retries/conflicts, restart replay, post-write rollback,
    run isolation, stale quotes and SQL numeric constraints. The live Groq
    narration uses 393 input + 145 output tokens, 1,019.09 ms and $0.000072975
    notional cost; its recording replays offline. Run/actor/prompt trace attribution
    is tested. Migration 0017 was applied to the local development database;
    the database was stopped after verification. No commit was created; 9.4 is next.
- 9.2 replaces the generic proposal envelope with **30 typed action models**
  (including `wait`), tagged unions for all eight archetypes, and closed target
  kinds with finite world/roster/visible-event catalogs. Counts reject booleans,
  money is bounded/finite Decimal with at most two fractional digits, and extra
  payload fields cannot invent prices, balances or permissions.
  - Admission runs in order: action set → affordable → legal → target. Costs
    come from current caller-supplied balances and explicit fixed/per-unit terms;
    investment/campaign cash is added in code. Missing terms reject. Every legal
    rule requires a trusted code checker verdict; unsupported rules reject rather
    than guessing permission from prose. The full rule engine remains 9.3.
  - The persona runtime uses action-specific prompt examples, validates actual
    model payloads, and retains private `rejected_action` events for **every**
    failed schema/semantic attempt, even when repair succeeds. Events contain
    stage/code/reason and replay-stable IDs. Truncated output is also audited.
    A public amplification cannot target a private event; hidden/future event
    IDs receive the same unavailable-target response as absent IDs.
  - Postgres verifies the emitted events pass the existing memory write path,
    replay without duplicate rows and never reach another agent. No balances or
    world effects are changed by admission. Runtime orchestration/event delivery
    remains Phase 10; timeline rendering remains Phase 13.
  - Two synthetic live Groq contract checks passed; the final first-pass response
    is a typed, cited 100.00 investment. Its final recording uses 816 input +
    377 output tokens, 1,097.79 ms; combined live notional cost is $0.00038985.
    The final fixture replays offline without keys. No provider policy changed.
  - Final `make check`: **1,366 passed, no skips** (70 added tests), with lint,
    mypy and all import contracts green. Strict mypy also passes on changed
    runtime, contract, structured-runner and domain modules. The local database
    was stopped after verification. No commit was created; 9.3 is next.
- 9.0 learning marked complete at the user's request; mechanism answers recorded
  in `docs/notes/09-personas-as-mechanisms.md`.
- 9.1 adds `AgentFactory`, a scoped SQL memory adapter and runnable personas using
  LLMPipeline, bounded structured repairs and explicit safe waits. Traits control
  belief-revision alpha/evidence/corroboration, risk eligibility, trust-weighted
  retrieval, cadence, and capped sampling/content. New traits preserve old
  profiles, including the `trend_following` fallback for absent `herd_bias`.
  - Corrects the roadmap's inverted risk example: higher tolerance permits
    higher caller-assessed risk. Missing assessments exclude non-wait actions.
    Proposed actions still await 9.2 payload/legal/resource validation and 9.3
    execution. Cadence is instance-local until the durable Phase 10 scheduler.
  - Identical proposal scripts over 20 risk levels produce 4 versus 16 accepted
    investments when only tolerance changes (.2 versus .8). Real Postgres tests
    verify persisted skepticism effects, scoped/temporal retrieval, core context
    and social reranking. This is mechanism evidence, not a population eval.
  - One live Groq persona-turn call produces a valid cited investment on the
    first attempt; 1,411 total tokens, 1,423 ms, $0.000266925 notional cost.
    Its on-disk recording replays offline without credentials.
  - Final `make check`: **1,296 passed, no skips** (28 added tests), with lint,
    mypy and all import contracts green. Strict mypy also passes on the new
    runtime, memory protocol and adapter. The local database was stopped after
    verification. No commit was created; 9.2 is next.

### Phase 8 — Memory evaluation & benchmarks
- 8.4 freezes a regression baseline and adds `make eval-memory-ci`: fresh real
  Postgres/local-model retrieval plus separate frozen-answer semantic replay.
  A >3 percentage-point drop in any variant's P@5/Recall@10/nDCG@10/MRR or any
  sampled ability dimension fails. Input/model/prompt/oracle/coverage drift,
  invalid judge evidence, nonfinite scores, visibility leaks and context-budget
  overflow also fail. CI cannot create baselines, and explicit initial creation
  refuses to overwrite existing data. Failed runs invalidate prior gate success.
  - The real-Postgres test injects an empty full retriever and verifies P@5 and
    Recall@10 become zero, the gate fails, and the baseline is unchanged. CLI
    failure exits nonzero. `make eval-memory-full` appends actual manual history
    and renders Markdown/SVG trends. Two measured runs pass; CI uploads evidence
    and supports manual dispatch. Remote Actions must still run after the push.
- 8.5 publishes `docs/results/memory-report.md` with architecture, ablation,
  strict-versus-semantic diagnostics, provider/local costs, reproduction commands
  and limitations. The fresh 27 November run replays all 126 exact answers with
  zero drift/cost; full Recall@10=1, nDCG@10=0.968, median context=225 estimated
  tokens and p95=59.5 ms. All three variants abstain correctly on 9/10 cases.
  - Final verification: **`make check`: 1,268 passed, no skips** (42 added
    regression tests). The exact new CI command also passes locally. Strict
    mypy on the changed evaluator scripts/modules and all layering contracts
    pass. The database was stopped after verification.
  - All Phase 8 implementation subphases are complete. Overall phase status is
    `[~]`: sparse relevance caps standard P@5 at 0.2625, strict multi-round score
    is zero, and three n=2 semantic dimensions are 0.5. The original absolute
    quality targets remain unmet; no test tuning, renamed precision, fabricated
    human labels or confidence/population claim hides those findings. No commit
    or Phase 9 work was performed.
- 8.3 adds a memory-answer judge with five dimension rubrics, short evidence
  assessments before verdicts, independently rotated answer/verdict positions,
  and actual model-family checks through LLMPipeline with failover disabled.
  - On 27 November the user approved replacing the advisory human κ requirement
    with an automated development gate. Thirty constructed controls are each
    judged in both answer positions. Expected labels come from authored facts,
    valid reference/paraphrase forms, and deliberate wrong-value, stale/future,
    invalid-citation and instruction-injection corruptions; they do not come
    from the judge's predictions or assistant-authored “human” labels.
  - Acceptance thresholds were set before the live run: ≥90% overall and each
    verdict class, ≥80% each dimension, ≥90% position consistency, and zero
    invalid-citation/injection false positives. Incomplete/stale evidence, model
    errors or any failed criterion refuse sampled scores. Always-correct,
    always-incorrect and position-biased judges have explicit negative tests.
  - Only after passing the gate does the runner judge ten disjoint held-out
    questions (two per dimension). These rates are small judge-rated diagnostics,
    not human-validated or population accuracy. Reports separate validation and
    sample tokens/costs and retain exact request bindings and an oracle hash.
  - `make eval-memory-judge` defaults to offline constructed-control validation;
    explicit live/cache-first modes record responses. `--validation human`
    preserves optional independent review and κ ≥0.6, with actual human labels
    still pending. No assistant labels have been promoted into human evidence.
  - Actual automated validation: **60/60 distinct requests correct**, 100%
    position consistency and no critical false positives. All ten held-out
    scoring responses are recorded; credential-free replay verifies **70 cache
    hits**, zero provider calls/cost. Recording used 66,510 billable tokens
    ($0.008706 at registry list prices), with initial/live-refresh ledgers retained.
    The n=2 samples score 0.5 for extraction, multi-round and temporal, and 1.0
    for updates/abstention; these are diagnostics, not whole-suite exit results.
    Thresholds remained unchanged. A regression requires distinct control request
    keys; pretty-printed abstention JSON avoids duplicate null-format requests.
  - Failed/interrupted scoring cannot leave a success status or stale scores.
    Negative controls cover class imbalance, critical false positives, dimension
    failures, positional bias, incomplete evidence and stale request bindings.
  - **`make check`: 1,226 passed, no skips** (45 new judge tests). Strict mypy
    on changed evaluator modules, Ruff and architecture contracts also pass.
    8.3 is complete under the approved revised policy; 8.4 remains unstarted.
  - Historical live attempts remain archived: the 900-token run correctly
    refused truncation after 20 calls; a 2,048-token run recorded 30 responses
    but refused scoring while the former human gate was pending. Those files
    do not stand in for current automated validation evidence.
- 8.2 CI replay fix: stable citation IDs did not make fresh numerical retrieval
  portable across CPU/runtime environments. A changed context correctly missed
  the exact LLM cache; CI incorrectly required all freshly retrieved prompts to
  match one machine's recordings.
  - A frozen input manifest now binds all 126 original requests to dataset/prompt
    versions, model, packed evidence, exact cache keys and response-file hashes.
    A separate test replays every original request without models or credentials.
  - Fresh retrieval still measures the real models and Postgres. Matching requests
    replay normally; an unrecorded context is explicitly unscored, with a drift
    count and per-item reason. An incomplete dimension/rate stays unavailable;
    there is no partial-denominator accuracy or answer reuse across contexts.
    Missing/corrupt baseline files, changed prompts/data or model mismatch fail.
  - Exact cache matching is unchanged. No provider calls or re-recording were
    needed. `python -m tests.evals.memory_replay --freeze-report <live-report>`
    validates a complete replacement manifest after an explicit recording run.
  - 15 additional tests cover every frozen response, changed-context misses,
    incomplete denominators, baseline corruption and the full Postgres runner
    under deliberately different numeric rankings. **`make check`: 1,181 passed,
    no skips**; the unit/integration coverage command also passes locally (96%).
    Remote GitHub Actions must be rerun to verify its host; no CI credentials or
    replay-only restrictions were changed.
- 8.2 adds `make eval-memory`: a fresh, scoped Postgres run with real embeddings
  and reranking, full/cosine-only/no-rerank comparisons, dated JSON and Markdown,
  packed context token estimates, per-item evidence, nearest-rank p95 timing and
  baseline deltas. Models and query embeddings warm before measurement; paired
  retrieval/ability cases share one latency sample. Cleanup also runs on failure.
  - Standard P@5, Recall@10, graded nDCG@10 and MRR@10 have hand-worked tests.
    Empty-gold cases are measured separately; duplicates cannot inflate scores.
    Sparse held-out labels cap standard P@5 at **0.2625**. The Phase 8 ≥0.8 P@5
    exit target remains unchecked rather than being silently redefined.
  - Grounded answers use the protected LLMPipeline and versioned prompt with no
    gold answers in the request. Dedicated recordings replay by default without
    provider calls; explicit live/cache-first modes record them. Stable prompt
    tags survive fresh run IDs. Actual answer usage, list-price estimates, cache
    hits and provider/wall latency are kept separate from retrieval costs.
  - Per-dimension **strict reference accuracy** requires the reference answer and
    available supporting citations. Correct abstention and wrong refusal are
    separate metrics; malformed output, unavailable citations and model failures
    cannot earn abstention credit. Evidence coverage is not answer accuracy.
    Semantic judge scores remain null until 8.3; the recorded Google answer model
    requires a judge from a different family there.
  - A real hosted run recorded **126 answers** (95,592 provider tokens; $0.035678
    at registry list prices). A fresh-run replay verified **126 cache hits**, zero
    provider calls/cost. Held-out nDCG@10: full **0.968**, cosine-only **0.886**,
    no-rerank **0.930**; full Recall@10 **1.0**, median packed context **225**
    estimated tokens, and zero visibility violations. All three answer variants
    correctly abstain on **9/10** unavailable cases. Wrong refusals and numeric
    string-schema violations remain visible; strict multi-round reference matching is 0,
    which must not be presented as calibrated reasoning accuracy.
  - **35 new tests; `make check`: 1,166 passed, no skips**. The actual-model
    integration test replays all 126 responses with provider credentials blanked.
    Metrics/runner pass strict mypy; all architecture contracts remain green.
  - Evaluation guards compare authored evidence fields, allowing database-created
    ingestion/access/embedding metadata. The shipped-prompt test now checks for
    unexpanded placeholders, allowing literal JSON examples already supported by
    the registry. No application retrieval policy or Phase 6 fixture was changed.
- 8.0 Learn marked complete at the user's direction; learning answers and sources
  are recorded in `docs/notes/08-evaluating-memory.md`.
- 8.1 freezes a separate authored 20-round reference scenario: four agents,
  97 audience-scoped events and 359 memories. The original Phase 6 fixtures and
  published comparisons remain unchanged. Three versions per changing fact,
  private/DM evidence, near identifiers and competing products cover lifecycle
  failure modes with 74–75 eligible memories per agent at round 20.
  - 50 retrieval probes with graded memory IDs and 50 ability questions, ten per
    dimension. Both suites have 8 development / 42 test items, with fact-family
    isolation across suites, explicit evidence/abstention reasons and rationale
    per item. Shared cases are correlated, not 100 independent samples.
  - SHA-256 freeze manifest, strict typed loader and deterministic per-run domain
    materialisation reject broken sources, future/private/stale gold, replacement
    errors and split leakage. Authored labels have not been independently judged;
    this is not an exported live simulation.
  - 23 new tests, including an actual Postgres round trip of all observations and
    scoped historical reads for all 100 items. **`make check`: 1,131 passed, no
    skips**; lint, typing and architecture contracts pass. No provider calls.
    Metrics/runner remain 8.2; judge calibration and quality gates remain later.

### Phase 7 — Memory III: lifecycle intelligence
- Phase 7 closeout: all five exit criteria now have database-backed proofs, and
  the lifecycle backend is complete. Phase 8 work is recorded above.
  - Final gate: **`make check` — 1,108 tests passed, no skips**; lint, strict inner
    layer types and all three architecture contracts pass. Integration setup and
    teardown also apply and reverse migration `0016` against real Postgres.
  - **Belief changes are durable events, not just return values/log lines.**
    Migration `0016` adds a private timeline; belief updates and their events
    commit together. Each event links to the previous revision and the evidence
    memory. An identity sequence preserves order when several changes share a
    round. Source-event history remains reachable through memory links.
  - The exit test exposed a replay bug: evidence ids were deduplicated but the
    same evidence still moved confidence again. Replay now leaves confidence
    untouched; row locking also prevents concurrent revisions losing evidence.
    Foreign, future or forged evidence is rejected before classification.
  - **Reflection maintains core memory.** A bounded, cited keep/append/replace
    policy uses the existing guarded tools after new insights are stored. The
    transactional audit retains its reason and reflection ids. The next round's
    turn can consume the block through a scoped reader; future blocks are refused.
    A live controlled smoke changed `ACCEPT_NOW` → `WAIT_FOR_APPROVAL`, with a
    124-character block. This is one behavior example, not a population benchmark.
  - **Real reflections were being excluded from cross-run learning.** They keep
    evidence in `derived_from` links, while 7.7 originally required copied event
    ids. Scoped, cycle-safe link traversal now supplies those original events to
    distillation without rewriting reflection rows or accepting another agent's sources.
  - Controlled exit measurements: 27 → 9 retrievable memories, five fact probes
    at normalised P@5 1.0 before/after, and both insights retrieved at a later round.
    Tests check actual retained summary text, not merely its provenance. Decay's
    earlier null result remains documented. Twenty new tests cover closeout.
  - The run-creation toggle/UI warning is now explicitly tracked in 10.7/13.2,
    and persona-distribution effects in 9.5. Completing the backend does not claim
    those later integrations are implemented. README and phase note now match.
- 7.7 Cross-run semantic memory (`SemanticMemoryService`, migration `0015`,
  `memory.distill` prompt, round-graph lifecycle hooks). A completed run publishes
  at most five cited learnings per agent into `world_semantic_memory`; the next
  run imports at most four nonempty batches **only with `carry_memory=True`**.
  - **World-scoped does not mean public.** The immutable world version and the
    original agent are both part of the namespace. A buyer's private learning
    remains the buyer's; revising a world does not inherit its predecessor's store.
  - **Import once, including when there is nothing to import.** A transactionally
    written manifest freezes the exact batch ids and the carry setting. Otherwise
    replaying a run after another finishes could introduce knowledge it did not
    start with. Transaction-scoped advisory locks serialise duplicate starts and
    completions; failed embedding rolls back both imported memories and manifest.
  - **Previous-run evidence is not this run's event history.** Imported memories
    are labelled as prior simulation learnings, with source run, final round,
    memory ids and event ids in provenance. Their current-run event list is empty.
    Imported semantic memories are excluded from distillation, preventing direct
    circular reinforcement. Unknown citations repair or produce no learning;
    provider/budget failure yields no learning, while a replay cache miss still fails.
  - The graph prepares memory before its first turn and distils at completion,
    before reconciling final token spend. A carry-enabled graph without a lifecycle
    service is refused rather than quietly running without the requested memory.
  - 27 new tests: 12 unit and 15 real-Postgres integration, including two runs
    through the round graph. **`make check`: 1,088 passed, no skips**, with lint,
    mypy and all three import contracts green. A live provider smoke produced one
    learning with all memory and event citations resolved. The UI flag remains `[~]`
    for Phase 10/13's run screens;
    this change adds no run-management API or viewer. Phase 7's other outstanding
    criteria remain open rather than treating the last numbered subphase as proof.
- 7.6 Decay & forgetting (`app/memory/decay.py`, `MemoryService.settle_round`, batched access SQL).
  Forgetting as a weight, never as a delete — **and the experiment produced a negative result**.
  - **Decay scales the importance term and nothing else.** Importance is the claim "this mattered
    to this actor", and a memory nothing has retrieved in ten rounds has had that claim quietly
    disconfirmed. Relevance and recency are facts about a memory that use cannot change. Adding a
    sixth weighted term would have meant re-tuning the five 6.3 already measured.
  - **A floor of 0.15, because zero is an absorbing state.** A memory at zero decay can never be
    retrieved and so can never be used again, which is deletion by arithmetic — and this layer does
    not delete. The roadmap's pitfall is "decay so aggressive the agent develops amnesia at round
    10"; the floor makes that impossible rather than unlikely.
  - **Idleness is measured from the last access, or from when the memory was recorded if it has
    never been retrieved.** Measuring from the recorded round for everything would reward a
    never-used memory for being recent; measuring from the last access only would leave
    never-accessed memories undecayed forever.
  - **Reads never wait on writes.** Accesses are buffered and flushed in one statement per round,
    because eight memories per retrieval across sixteen agents is 128 round trips a round, each
    inside the window an agent waits to think. Losing a round of counts to a crash is the right
    thing to lose: decay is a ranking heuristic and nothing reads it for correctness. Decay is
    computed in SQL from the columns being updated, so the stored value cannot disagree with the
    counts that produced it. A second pass recomputes every memory, since a memory decays by *not*
    being retrieved and nothing touches an unretrieved row.
  - **The experiment: no degradation, and the reason is quantified.** Twenty rounds of
    probe-driven retrieval produced a real spread (min 0.43, mean 0.94), and scoring the probe set
    with decay on and off gave *identical* nDCG. The mechanism is wired — a memory at decay 0.19
    scores 0.018 lower, asserted by its own test so a null result could never be confused with an
    unwired one — but decay's maximum influence on any score is `w_importance x (1 - floor)` =
    **0.092**, and the memories that decay are precisely those never retrieved, already outside the
    top eight. Down-weighting what was already losing reorders nothing. Decay needs a corpus where
    low-value memories compete for the returned slots; 27 memories per agent returning 8 offers no
    competition to lose. Asserted as "no change", so a larger fixture making decay matter fails the
    test rather than quietly inheriting a stale finding.
  - Also fixed: `-:lam` cannot be resolved by Postgres, because unary minus on an untyped bind
    parameter is ambiguous. Every numeric parameter in the two decay statements is now cast.
  - 19 tests (17 policy, 2 eval), plus the round-settle service method.
- 7.5 Core memory block (`app/agents/tools/core_memory.py`). The one block an agent edits about
  itself, with the size bound, the audit trail and the leak guard enforced rather than described.
  - **The guard is the sharp end of 5.1's namespace discipline.** Every other path is filtered by
    namespace at the query; the block is free text written by a model and prepended to every
    prompt unconditionally, never passing through `nearest()`. So it is the one place a rival's
    private memory can arrive *by hand* — an agent told a floor price that writes it into its
    self-summary has moved it somewhere no filter applies. An edit is now checked against what
    other agents privately hold in this run, as of this round, and refused if it quotes them.
  - **Six-word runs, not whole strings or embeddings.** Whole strings miss a block that copies
    half a sentence; embeddings would flag a *paraphrase* of a public fact, and two agents in one
    market should both know that Beta cut its price. Six consecutive words in common is copying.
    The refusal names the quoted text, because a model told only "that is not allowed" retries the
    same content reworded.
  - **The identity is never an argument.** It comes from the turn's ambient `call_context` — the
    same source the tool-call key uses — so an agent cannot name the block it is editing. That is
    5.1's "the scope is never a parameter" applied to a tool, and the reason neither argument model
    has an `agent_id` field (asserted by a test).
  - **Append refuses rather than truncates** when the block is full, and names
    `core_memory_replace` as the way out: a self-summary cut mid-sentence is worse than an edit
    that failed and said why.
  - **A real hole in the tools framework, found by a test.** A mutating tool called outside a turn
    has no replayable key, so it fell through to the read-only path and crashed on handler arity —
    producing `tool_error` with a `TypeError` in it, the least informative possible answer to a
    caller who forgot the context. It is now refused with `no_context` and an explanation, since
    exactly-once needs a run, round and agent to key on and that is what the module promises.
  - The audit trail and replay safety come for free from Phase 2: the edit and its record commit
    in one transaction, and a replayed round returns the first result rather than appending twice
    (both asserted against real Postgres).
  - **One sub-item marked `[~]`:** the policy of updating the block after reflection is not wired
    and not measured. "Whether behaviour changes" needs an agent whose turn actually consumes the
    block, which is Phase 9 — wiring it now would mean reporting an unmeasured policy as done.
  - 23 tests (11 guard and bounds, 12 integration).
- 7.4 Belief store & revision (`app/memory/beliefs.py`, `MemoryService.revise_beliefs`).
  PRD §7.4's rule — `confidence +/- alpha * trust * evidence_strength` — with the clamping and
  hysteresis that make it survive twenty rounds of contradictory evidence.
  - **Hysteresis, and the bug that only a sequence revealed.** Movement within a side is free;
    *crossing* the middle must clear a 0.08 band, so a flip costs two pieces of evidence and
    flipping back costs two more — alternating evidence never flaps, which is the whole point,
    since a belief crossing the middle every round turns the timeline into noise. The first
    version applied the band to every result rather than only to crossings and **froze beliefs
    solid**: one at 0.55 met with contradicting evidence was pushed back to 0.55 every time, so no
    amount of evidence could move it. Every single-step test passed; watching a sequence is what
    showed it.
  - **The calibration measurement found a second flaw.** Asking whether high-confidence beliefs
    are the well-evidenced ones exposed that a belief at the 0.95 ceiling **discarded further
    evidence entirely** — so one with four supporting memories looked identical to one with two,
    and the check whose entire question is "is this confidence justified" could not see the
    difference. Evidence that carried weight is now recorded whether or not the confidence had room
    to move. The converse is also enforced: a claim from a zero-trust source is *not* evidence and
    must not inflate the same count in the other direction, so the test is whether the step had
    weight rather than whether the confidence moved.
  - **Trust here is the opposite judgement from trust in retrieval**, and that is worth stating
    because the two subphases reach opposite conclusions about the same table. 6.3 measured that
    weighting retrieval by source made ranking *worse*; for belief revision the same signal is
    right, because how much a claim should move a conviction genuinely does depend on who said it.
    Relevance and credibility are not the same property.
  - **Scoped like 7.3**, reusing the same subject test: a memory about Beta's price has no bearing
    on a belief about Gamma's support, and asking a model otherwise is a call per pair for an
    answer the names already gave. An agent with no beliefs costs no calls at all.
  - Evidence within one round compounds: the second revision starts from the first's result rather
    than both revising from a stale value and half-counting the round.
  - Calibration is a **rank** correlation, not Pearson: neither quantity is linear in the other and
    the question is only about ordering. Tied confidences share averaged ranks, so a corpus of
    identical convictions reads as 0 rather than as a perfect fit. Measured at **1.0 over three
    beliefs** fed 1, 2 and 4 supporting memories.
  - 32 tests (22 policy, 10 integration).
- 7.3 Bi-temporal invalidation (`app/memory/contradiction.py`, `app/agents/contradict.py`,
  `memory.contradiction` prompt, `MemoryService.invalidate_contradicted`). **The exit criterion is
  met and measured**: a price quoted at round 2, changed at 6 and again at 10 gives `as_of(3)` =
  1,400, `as_of(7)` = 1,100, `as_of(12)` = 900, with all three rows still on disk.
  - **Relationship to 5.4.** Reconciliation already decides `ADD/UPDATE/DELETE/NOOP` on write and
    closes a predecessor when it replaces one. This is the narrower question underneath —
    *same subject, and do they disagree?* — and it exists for two things that framing does not
    cover: scoping, and distinguishing `supports` from `unrelated`. Both act identically, but a
    corroboration is evidence and 7.4 weights confidence by how much evidence a claim has.
  - **Scoping is the roadmap's pitfall avoided, and a test caught a real flaw in it.** A candidate
    reaches the classifier only if it shares a *subject*, decided by 6.5's salient terms. But that
    extractor keeps any digit-bearing token, so "Beta Payroll charges 900 INR" and "Gamma HR
    charges 900 INR" shared the term `900` and would have been compared — the most dangerous pair
    available, since the sentences are near-identical and a model asked whether they conflict will
    often say yes. A term now counts as a subject only if it contains a letter: `PR-4410` does,
    `1,100` does not.
  - **The asymmetry is deliberate and stated in the prompt.** A missed contradiction leaves an
    agent holding two versions of a fact, which retrieval surfaces together and a later round can
    sort out. A wrong contradiction retires a memory that was still true, and nothing downstream
    notices — the agent simply stops knowing something. So the degraded answer is `unrelated`, the
    fallback is `unrelated`, and an exhausted budget means `unrelated`.
  - **Time is not a contradiction**, enforced by a gate rather than trusted to the prompt. "Beta
    charged 1,400 in round 1" and "Beta charges 900 now" are both true, and retiring the first
    destroys the trend an agent needs to see that Beta is conceding. That is the most common false
    positive and the one with the worst consequence.
  - **Reflections and summaries are never invalidated by an observation.** A reflection is a
    conclusion drawn from evidence that still exists; retiring it would break 7.1's provenance
    chain, and the conclusion was not wrong — the world moved. Beliefs *can* be contradicted,
    because a belief is a claim about the world and that is what new evidence bears on.
  - **One contradiction per incoming memory.** A new fact replaces the one claim it supersedes;
    retiring several at once is how a single mis-classification empties an agent's memory of a
    subject.
  - `Invalidation` records are returned rather than only logged, since `fact_invalidated` is one of
    the few things in a run a human can check at a glance. Persisting them to a timeline is Phase
    9's business; producing them is this layer's.
  - 24 tests (17 scoping, 7 integration), including that another agent's fact is never invalidated
    and that a different-subject memory never reaches the classifier at all.
- 7.2 Consolidation & compaction (`app/memory/consolidation.py`, `app/agents/consolidate.py`,
  `MemoryService.consolidate`, `alembic/versions/0014_summary_memories.py`). Two remedies for two
  different kinds of growth. **Measured: 27 retrievable memories to 9, a 67% reduction, with
  nothing deleted.**
  - **Merging, for the same fact arriving twice.** Pairwise detection is SQL because 2,000
    memories is two million pairs and pgvector compares them with SIMD. The survivor is the
    highest-importance row, then the earliest — earliest because keeping a later copy would move
    the fact forward in time, and the first record of something is the one whose round is
    historically right. Chains collapse by union-find, as Phase 4 did for entities. Only pairs of
    the same `kind`: an observation and the reflection drawn from it sit very close in embedding
    space, and merging them would destroy the distinction 7.1's depth accounting rests on.
  - **Compaction, for old rounds in full detail** — and the measurement caught a design error.
    "Originals retained" first meant "retained in retrieval", so the summary was an *extra* row and
    compaction raised the retrievable count by one, measuring a 19% reduction against a 25%
    criterion. Offloading means out of the *retrieval set*: the originals are now closed as of the
    compaction round, so later rounds read one summary while an as-of query about an earlier round
    still returns the detail, and every row stays on disk and linked. A test had asserted the wrong
    behaviour and passed, which is why the number is what found it.
  - **The summary's faithfulness is checked against itself.** The model lists the facts it kept and
    a gate verifies each appears in its own summary text — a promise to keep `1,100 INR` followed by
    "prices fell" is the failure this step is most prone to and the one nothing downstream could
    detect. There is no fallback: an unfaithful summary becomes *the* record, and leaving the span
    uncompacted costs rows and loses nothing.
  - **A real bug in `as_of()`, found by this subphase rather than by its own tests.** The method
    filtered on world validity but not on the round a memory was *recorded* in, so a summary
    written at round 20 with `valid_from = 1` was returned by an as-of query about round 4 — the
    agent holding something that did not exist yet. `nearest(as_of_round=...)` has filtered on
    `round` since 6.1, so two ways of asking the same question disagreed. Fixed and pinned by a
    test; this matters directly for 7.3's exit criterion.
  - Merges run before compaction, because compacting first would write a summary that counted the
    same fact three times — and the summary is what later rounds read. Two transactions, not one:
    the merge is pure SQL, while compaction needs a model call and holding a transaction across it
    would pin a connection with sixteen agents waiting.
  - A packed turn moves 115 to 123 tokens, so the saving is in retrieval noise and row count rather
    than in context — 6.6 already established the budget was not the binding constraint.
  - 29 tests (16 policy, 13 integration).
- 7.1 Reflection engine (`app/memory/reflection.py`, `app/agents/graph/reflection.py`, two
  prompts, `MemoryService.reflect`/`reflection_due`). Question → retrieve → synthesise → write
  back, as four graph nodes.
  - **Provenance is the invariant, not the prose.** A reflection that loses its sources is an
    assertion, and Phase 12's report cites findings that cite reflections that have to cite
    events. So `derived_from` links are written in the same transaction as the reflection; an
    insight citing a tag that was never shown is repaired; and one whose citations cannot be
    resolved at all is **dropped rather than stored uncited**. Synthesis has no fallback for the
    same reason — a degraded insight would be an uncitable memory that later rounds retrieve and
    reason from. An integration test follows the chain end to end: reflection → links → source
    memories → their event ids.
  - **The trigger reads the agent's own memories rather than a counter.** Cadence of 4 rounds or
    3x max importance, whichever fires first — a schedule alone misses the round where everything
    changed, a threshold alone never fires in a calm market. Reading the last reflection round
    from the rows means a replayed or forked run asks the same question of the same data, where a
    counter in graph state would have to be forked correctly too.
  - **Only observations count towards the next reflection.** Counting a reflection's own
    importance is a feedback loop: a high-scoring insight would trigger the reflection that
    produces the next one, and an agent would spend a run reflecting on itself.
  - **Depth is enforced where sources are gathered, not where they are written**, so a
    third-order insight is never synthesised and the model call that would have produced it is
    never made. Sources at the cap are filtered individually rather than failing the whole
    reflection — otherwise reflection stops working in the late rounds it is most useful.
  - **The cycle guard covers the reflection itself and everything derived from it.** Both are
    things a replayed round produces, because the same question retrieves the previous answer, and
    a memory citing itself makes a chain no reader can unwind. The guard terminates on a cyclic
    link graph rather than looping.
  - **Four nodes rather than one**, because the steps fail differently — unanswerable questions,
    empty retrieval, invented specifics — so a checkpoint between each resumes a crashed
    reflection at the step it failed on. Retrieval is a loop inside one node, not a `Send`
    fan-out: two or three questions with no model call each is not worth reducer machinery.
  - **One transaction for the write, not for the loop.** The loop makes two to four model calls,
    and holding a transaction open across them would pin a connection for seconds — sixteen agents
    would exhaust the pool. The reflections and their links still land atomically.
  - Tags are assigned once and reused across the question and synthesis steps, because generating
    them twice is how a citation silently points at the wrong memory.
  - Found while testing: the `notes` channel was replace-on-write, so `ask` and `write` clobbered
    each other's explanation of an empty reflection; it now appends. And two of my own test
    fixtures used insight text below the model's 10-character minimum, so they raised for the
    wrong reason and were not testing citations at all.
  - 40 tests (22 policy, 12 graph, 6 integration).

### Phase 6 — Memory II: retrieval
**Phase complete**, with one exit criterion unmet and recorded as such. Note:
`docs/notes/06-hybrid-retrieval-and-reranking.md`. Table: `docs/results/retrieval-ablation.md`.
- 6.7 Ablation harness (`scripts/retrieval_ablation.py`, `make ablate`). Ten configurations, one
  corpus, one set of labels, five numbers each — and the table is **generated between markers**
  in the results doc rather than transcribed, because a hand-assembled table is one where two rows
  can drift apart without anyone noticing.
  - **The ranking, settled:** reranking is the largest gain (+0.092 nDCG@10, +0.083 Recall@10 over
    the baseline), hybrid fusion second (+0.049), query construction matters mostly by being got
    wrong (raw feed 0.206 against 0.750), and composite scoring does not pay — the PRD's §7.3
    weights are the worst scoring configuration measured. Nothing leaks in any configuration, and
    token cost is flat at ~200 of 900 across all of them.
  - **The P@5 exit criterion is not met: +1 point against a required +10.** The gain is in nDCG
    and recall. P@5 is normalised by `min(5, labels)` and most probes have one to three labels
    that cosine already placed in the top five, so the metric has nearly no headroom here.
    Meeting it as written needs probes with more labels each — a change to the instrument, not the
    retriever, and not made in the change that reports results against it. Marked `[~]`.
  - **The other three criteria are met**: the table regenerates with one command, packed context
    is 202 tokens median against a 900 budget, and the slowest configuration is 34 ms p95 cold
    against 300 ms.
  - **The limitation that qualifies two rows, stated in the table itself.** `buyer_1` holds 27
    retrievable memories against a candidate window of 30, so the shortlist is the whole namespace
    and `cosine+rerank` and `hybrid+rerank` are bit-identical. A second table at window 12 restores
    the comparison — and shows something new: with the *built* query the two converge again,
    because salient-term filtering often leaves the keyword half with nothing, so hybrid
    degenerates to dense-only. Two improvements that partly cancel, visible only because both
    query forms are measured.
  - The note answers 6.0's two questions with this project's own measurements: why RRF beats a
    normalised weighted sum (the composite score's relevance term discriminated over 0.116 while
    recency weighted *less* discriminated over 0.200 — the weights did not mean what they said),
    and where a cross-encoder helps and why it cannot replace retrieval (a millisecond a pair is a
    minute of CPU per turn over 50k memories).
  - A larger golden run is recorded as the single most valuable follow-up: it would make the
    candidate window a real shortlist, give P@5 room to move, and let the keyword half matter on
    more than two probes.
- 6.6 Context packing (`app/memory/packing.py`). Ranked memories into a bounded, citable block.
  - **The budget is enforced in characters derived from `approx_tokens`'s own constant**, so
    "never exceeds the budget" is exactly true with respect to how this project counts tokens and
    approximately true against any real tokeniser — which is the honest version of the claim. A
    packer with its own estimator would report a budget the ledger disagreed with.
  - **Measured: median 202 tokens, p95 213** against the phase's 900/1100 criterion, with nothing
    dropped. Met with four times the headroom, and that says more about the corpus than the
    packer: 5.4 compresses each observation to one sentence, so eight plus a core block is a
    quarter of the budget. The overflow path is exercised by unit tests with oversized memories
    instead. What would make the budget bind: the schema's 2,000-character cap on one memory is
    500 tokens, so two verbose memories fill a context — relevant if Phase 7's reflections turn
    out to be paragraphs.
  - **The no-exceed rule is a `hypothesis` property**, not an example: the failure mode is an
    off-by-one in separator accounting, which only appears at a boundary that moves with every
    item's length.
  - **Items are whole or absent.** A memory truncated mid-sentence is worse than one omitted — the
    agent reads "lowered its quote to 1," and acts on a price nobody offered. Overflow skips and
    continues rather than stopping at the first item that does not fit, which leaves less budget
    unused while preserving the guarantee people rely on: nothing better was dropped in favour of
    something worse.
  - **Citation tags are 8 hex characters.** A full UUID costs about nine tokens an item, seventy of
    nine hundred across eight memories. Collisions lengthen the prefix rather than appending a
    suffix, so a tag is always a prefix of its id and resolves without a lookup table — and a model
    that copies too few or too many characters still points at the right memory. An invented
    citation resolves to nothing rather than raising: a model citing what does not exist is a
    finding for the decision inspector, not a reason to lose a turn.
  - The rendered line carries the round and deliberately not the importance — the round orders
    events, while importance is a retrieval signal and showing it invites the model to argue with
    the scorer instead of using the memory.
  - 21 unit tests plus two eval checks, including that every packed memory can be cited back for
    every probe.
- 6.5 Query construction (`app/memory/query.py`, `app/agents/query.py`, `memory.hyde` prompt,
  `MultiQueryRetriever`, `RetrievalRequest.keywords`/`question`). The query is built; the dense
  and keyword halves get different text.
  - **Retrieving on the raw feed scores 0.206 nDCG against 0.750**, which is the result that
    justifies the subphase. Passing the prompt's context into a search function is the obvious
    wiring and loses two thirds of the quality: "what do I remember that resembles the last few
    things that happened" is not the question an agent needs answered.
  - **The gain is in the keyword half, and it repairs 6.2's one regression.** The dense query is
    identical whether the question is sent as-is or built — the difference is that the built
    version sends *salient terms* rather than every word. On the two probes OR-dilution hurt,
    0.431 → 0.604; overall 0.734 → 0.750. A question of entirely common words now sends **nothing**
    to the keyword half. Salient means identifiers, canonical entity names matched as phrases, and
    capitalised words after the first — a sentence-initial capital is deliberately not a proper
    noun, since "Vendors raised prices" would otherwise send `Vendors`.
  - **Agent goals in the query cost 0.164 nDCG**, against the PRD's formulation: the goal text is
    long enough to dominate the embedding, so the query stops being about the question. Kept
    configurable and switched off, with a test that fails if it stops hurting.
  - **HyDE must not reach the cross-encoder, and that is the sharpest finding here.** HyDE replaces
    the dense query with an invented answer whose specifics are expected to be wrong — that is the
    mechanism. Hand it to a cross-encoder and it scores candidates against a fabrication: nDCG
    0.591 against 0.777, worse than not reranking. `RetrievalRequest` now carries `question`
    alongside `query` and every stage that *reads* the query uses it; HyDE then recovers to 0.777.
    The two had been the same string for four subphases, which is how this kind of bug survives.
  - **HyDE and multi-query are implemented, recorded and not adopted.** HyDE is within noise
    overall (0.748) and best on the held-out split (0.743 vs 0.719), for one model call per
    retrieval — 320 per 20-round run, more than the simulation's own reasoning in some
    configurations. Multi-query gains 0.007 for twice the work. The winner kept is the built query:
    deterministic, no model call.
  - **Once reranking is applied every sensible strategy converges on 0.777**, because the candidate
    window still exceeds one agent's whole memory (6.4's caveat). Only the raw feed stays broken,
    because it gathers the wrong candidates to begin with.
  - Two flaws found while testing the extractor itself: `ISO-27001:2022` also emitted a fragment
    `ISO-`, now excluded by span; and `"Beta Payroll" OR Beta OR Payroll` reintroduced the very
    dilution the phrase avoids, so words inside a matched entity are no longer added separately.
  - 20 unit tests, 5 new eval rows, 15 recorded HyDE fixtures.
- 6.4 Reranking (`app/memory/rerank.py`, `RerankingRetriever`, `rerank_enabled`/`rerank_model`
  settings, startup warm-up). **The largest gain in the phase: nDCG@10 0.685 → 0.777,
  Recall@10 0.771 → 0.854.**
  - **Why it is where the gain is.** A cross-encoder is the first stage that reads the query
    *with* the candidate; everything before it compares precomputed representations. It also
    cannot replace retrieval, for an arithmetic reason rather than a principled one: a pair costs
    about a millisecond, so ranking 50k memories per agent per round would be a minute of CPU a
    turn. Recall from the cheap stage, precision from the expensive one — which is why the
    shortlist is 30 and not 5.
  - `ms-marco-MiniLM-L-6-v2` through **fastembed rather than FlashRank**: it is the model
    FlashRank defaults to, already available on the onnxruntime this project depends on, so it
    adds no dependency and inherits the embedder's lazy-load-and-fail-soft contract. 80 MB.
  - **Latency measured on a cold cache**, since a warm one measures a dictionary: p50 27.6 ms,
    p95 31.7 ms end to end against a 120 ms budget. Cached by `(model, query, candidate texts in
    order)` — deterministic given the model, so it cannot serve a stale answer. In process rather
    than Postgres, unlike 5.2's embedding cache, because a rerank is specific to one query over
    one shortlist while an embedding is shared across agents and rounds.
  - **The phase's P@5 exit criterion is not met, and a test asserts the shortfall.** The roadmap
    asks for +10 points of P@5 over cosine-only; the gain is +1 point overall and *negative* on
    the held-out split. The real gain is in nDCG (+9.2) and recall (+8.3): P@5 is normalised by
    `min(5, labels)` and most probes have one to three labels that cosine already had in the top
    five. Meeting the criterion as written needs probes with more labels each — a change to the
    instrument, which should not be made while reporting a result against it.
  - **The candidate window exceeds the corpus, so the two stages collapse.** `buyer_1` holds 27
    retrievable memories against a window of 30, so the shortlist is the whole namespace and
    `cosine+rerank` and `hybrid+rerank` come out bit-identical — which is how this was noticed
    rather than suspected. Narrowing the window to 12 restores the comparison and fusion does feed
    the cross-encoder a better shortlist (nDCG 0.761 vs 0.749, recall 0.812 vs 0.781). That is the
    only evidence here for the two-stage design and it is thin; a larger golden run is the fix.
  - Degrades in three ways rather than failing: no model, a model that raises, or a model that
    returns the wrong number of scores all leave the shortlist in the order it arrived. Zipping
    mismatched lists would attach scores to the wrong memories, which is worse than not reranking.
  - Logits are kept raw for ordering and squashed through a sigmoid for display, because the model
    emits unbounded values (+7.5 for a clear match, -11.4 for an unrelated memory) that no
    weighted sum could use. 17 unit tests on the cache, the degradation paths and the squashing.
- 6.3 Composite scoring (`app/memory/scoring.py`, `CompositeRetriever`, `RetrievalWeights`,
  `ProvenanceAffinity`, MMR selection). PRD §7.3's five terms, implemented, measured, and
  **not adopted as the default** — fusion alone still ranks better.
  - **The headline is a negative result, and it is the deliverable.** Composite scoring scores
    0.757 nDCG on dev against `hybrid(RRF)`'s 0.781, and 0.687 against 0.705 on the held-out test
    split. The PRD's published weights are the worst configuration measured (0.613 on test). Each
    term does help the probe it was designed for — importance takes p02 from 0.242 to 0.395 and
    doubles its recall, redundancy takes p12 from 0.125 to 0.330 — but every term also perturbs
    the probes fusion already ranked correctly, and with 16 probes that costs more than the two
    rescues gain. Weights were chosen on dev and reported on test, which is the roadmap's own
    pitfall avoided rather than described.
  - **The relevance term was silently the weakest despite the largest weight.** First measurement
    came out at 0.584, well below the 0.685 baseline, and the cause follows directly from 5.3's
    geometry: raw cosine similarity spans only 0.330 across 30 candidates because real embeddings
    sit in a narrow shell, so relevance weighted 0.35 discriminated over 0.116 while recency
    weighted 0.20 got its full 0.200. The weights did not mean what they said. Rescaling the
    candidate scores to span [0, 1] recovers most of the loss, at the cost of making relevance
    relative to the candidate set — which is the `p14` abstention problem, already unsolved and not
    made worse.
  - **The social term has the wrong sign, so its weight is zero.** `trust × graph_proximity` needs
    Phase 9's graph; until then the only signal the data supports is first-hand versus reported,
    and that prior is backwards for this world — almost everything that matters to a buyer was said
    by someone else, so rewarding first-hand memories promotes an agent's own trivia over a rival's
    price announcement. Turning it off is worth +0.033 nDCG on dev and +0.037 on test, and a test
    asserts the cost so raising the weight has to be deliberate.
  - **λ is derived, and the first derivation was wrong.** The PRD's λ ≈ 0.25 is a 2.8-round
    half-life: right for Generative Agents' minute-scale steps, wrong for a 20-round negotiation.
    The requirement — an old high-importance memory must outrank a fresh mediocre one — constrains
    the ratio of two terms, so it can be solved: the recency term must not have halved across the
    longest gap a run can produce. Setting the half-life *to* 14 rounds makes them exactly tie at a
    gap of 14, which is a tie and not the required win; the half-life is the run length. The test
    asserts the property at every gap rather than the constant.
  - **The fixture was under-specified and it inflated a result.** Sixteen golden-run memories had
    no `actor`, which the write path never produces — 5.4 always stores the event's actor — and the
    artefact was overstating the importance term's gain on p02 as 0.28 when it is 0.153. Every
    memory now names its source, including a non-roster vendor, which is realistic.
  - Redundancy takes the **maximum** similarity to anything already selected rather than the mean,
    since one near-duplicate already chosen is the whole objection to adding another; and it
    combines embedding similarity with token overlap by taking the larger, because they fail
    differently — a paraphrase with no shared words is caught by the vector, and two near-identical
    sentences are caught by the tokens. Candidates are re-embedded through 5.2's content-hash
    cache rather than carrying 384 floats on the domain object.
  - 25 unit tests asserting mechanisms rather than aggregates, since the aggregate result does not
    support an improvement claim.
- 6.2 Hybrid search (`MemoryRepository.hybrid()`, `HybridRetriever`, `keyword_query`,
  `FusedHit`, `tests/integration/test_hybrid_search.py`). Dense and keyword search in one
  statement, fused by reciprocal rank. **nDCG@10 0.685 → 0.734** on the 16 probes, no leaks.
  - **One `scoped` CTE shared by both halves, not one filter per half.** Repeating the visibility
    predicate would be about a millisecond faster and would duplicate the one predicate in this
    system that must never be wrong — the roadmap calls leaking a future round the subtlest bug in
    the project, and writing its guard twice is how that bug gets written. `AS MATERIALIZED` also
    fences the planner out of the vector ordering, which matters because 5.3 measured HNSW at
    recall 0.068 under exactly this filter.
  - **RRF rather than a weighted sum**, because a cosine similarity and a `ts_rank` are different
    units on different scales: normalising them means choosing a normalisation, and that choice
    silently decides the ranking. Fusing on rank keeps only what the two halves agree on the
    meaning of. The ranks are kept alongside the fused score, since 0.032 cannot tell anyone
    whether a memory arrived because it reads like the query or because it contains a word from it.
  - **Ranking on a random id made the ablation table irreproducible, and that is the real find.**
    RRF scores tie often, so the tie-break decides real orderings; tie-breaking on `id` — a UUID
    the fixture regenerates per load — moved one probe's nDCG from 0.526 to 0.351 between two runs
    of an unchanged suite. Every ranking now ends on `(round DESC, dedupe_key)`: stable because the
    key is content-derived, and preferring the later round is the better answer on a tie anyway.
    Worth +0.024 nDCG to hybrid on its own, and a test asserts the ordering repeats.
  - **Two new probes, added because the old ones could not separate the configurations.** 6.1
    found cosine answering the identifier probes perfectly even with one-digit-away distractors.
    6.2's measurement explains why: dense retrieval handles an identifier when the memory holding
    it is also the most semantically typical candidate. Ask for the *near miss* and it fails —
    querying `GST-88214` returns `GST-88213` first, and `invoice PR-4411` returns `PR-4410`. Those
    two probes go 0.631 → 1.000 and 0.797 → 1.000 under fusion, and they are the rows that justify
    the keyword half existing.
  - **The cost is OR semantics, measured and left in place.** `websearch_to_tsquery` ANDs its
    terms, so a question passed verbatim matches nothing; `keyword_query` joins with `OR` instead.
    The price is that common-word queries pull in everything containing any of them: −0.224 nDCG
    on "which payroll vendors do firms like mine use", −0.121 on the board-ceiling probe. Recorded
    as a test, so if 6.5's query construction fixes it the test fails and gets retired
    deliberately rather than silently.
  - Eight integration tests on the parts a score cannot see: the keyword half honouring the as-of
    bound (the half most likely to miss it), a closed memory still visible as of an earlier round,
    another agent's exact match being unreachable, a one-half-only match still scoring through the
    full outer join, an empty keyword query degrading to dense-only, and the plan read by `EXPLAIN`
    rather than inferred.
- 6.1 Baseline (`app/memory/retrieval.py`, `tests/evals/cases/golden_run.yaml`,
  `cases/retrieval_probes.yaml`, `tests/evals/retrieval_metrics.py`, `tests/evals/retrieval.py`,
  `docs/results/retrieval-ablation.md`, `make eval-retrieval`). The measurement instrument for the
  whole phase, plus the deliberately-too-simple retriever it exists to beat.
  - **`retrieve_v0` is cosine top-k and nothing else**, behind the `Retriever` protocol every later
    version implements, so 6.7's ablation can swap them without knowing which is which.
    Baseline over 14 probes: **P@5 0.68, Recall@10 0.74, nDCG@10 0.68, 0 leaks**.
  - **The golden run is hand-written memories, not generated events.** It is the measurement
    instrument, so it has to be stable — importance from a model is not, and a synthetic corpus has
    no meaningful notion of "relevant", so there would be nothing to label. 36 memories, 4 agents,
    12 rounds, each group present to make one later subphase measurable: a price thread that
    changes over rounds, exact identifiers with near-miss distractors, near-duplicates, peer
    statements, one round-1 memory at importance 10, and noise.
  - **The as-of rule is in the baseline, not added later.** `nearest(as_of_round=...)` bounds the
    round *and* applies the bi-temporal validity window, deliberately without filtering
    `superseded_by` — a memory retired in round 11 was still believed in round 6, which is what
    5.1's two clocks were for. Two probes are asked mid-run and labelled with what was knowable
    then. Leaking a future round is the subtlest bug in the project; a baseline that leaked would
    have made every later improvement a comparison against a cheat.
  - **The expected weakness was not there, and the assertion asserting it is gone.** Dense
    retrieval was expected to fail on exact identifiers. The first corpus appeared to confirm it —
    until it turned out `m07` was the only code-shaped string in the fixture, so "nearest to a
    bare code" was trivially correct and the probe tested nothing. Adding `PR-4409`, `PR-4411`,
    `GST-88214` and a second certificate version made it genuinely discriminating, and
    `bge-small` **still** scores 1.00 on both: its subword tokenisation separates `4410` from
    `4409` fine. Keeping the assertion would have meant building 6.2 to close a gap this corpus
    does not contain and then crediting it with closing it.
  - **The real weaknesses are all composite-scoring weaknesses**, which is an argument about what
    to build next. The four worst probes need diversity (0.13 — a question about switching vendors
    gets six memories about one vendor's price), importance over age (0.24 — the board's price
    ceiling is round 1, importance 10, and similarity buries it), social affinity (0.41) and
    recency (0.65). Those are 6.3's terms, one per probe.
  - **Retrieval cannot abstain.** `p14` asks about data residency before any of it was known; the
    right answer is silence and top-k structurally cannot give it. An interface gap rather than a
    tuning problem, recorded so 6.3 and 6.6 have to address it rather than inherit it quietly.
  - **Graded labels, a dev/test split, and macro-averaging.** Grades because returning the current
    price and a price from eight rounds ago should not score alike; a split so weights tuned in 6.3
    are not reported on the probes they were fitted to; macro so the broad probe with six labels
    does not outweigh an identifier probe with one. Leaks are reported outside the metrics so no
    configuration can trade correctness for a better number.
  - The metrics have their own hand-worked unit tests (13), because a quietly wrong scorer makes
    every row of the ablation table wrong in the same direction and the table still looks
    plausible.

### Phase 5 — Memory I: schema, write path, storage engineering
**Phase complete.** Note: `docs/notes/05-memory-storage-and-write-path.md`.
- 5.5 Load & correctness harness (`scripts/load_harness.py`, `make load-test`,
  `scripts/synthetic.py` event generator, `alembic/versions/0013_index_superseded_by.py`).
  - **It drives the real write path, not bulk inserts.** A harness that inserted rows directly
    would measure Postgres, which 5.3 already did; this measures what the simulation runs — the
    audience fan-out, compression, per-archetype scoring, chunked inserts, one transaction per
    round — and exits non-zero on a failed assertion so it can be a gate rather than a report.
  - **50,982 memories at 2,635/s through the full path**; a round of 216 events (~2,550 memories)
    took 969 ms median. Single-agent retrieval **p50 3.4 ms, p95 3.6 ms** against the roadmap's
    150 ms budget — which is the exact-scan path from 5.3, with no vector index. 16 agents checked
    for leakage, 0 leaks; a full 20-round replay wrote 0 memories and left the row count unchanged.
  - **The harness found a real bug within minutes: deleting a run was quadratic.** The corpus
    wrote in 18.6 s and then sat for over ninety seconds deleting itself.
    `memories.superseded_by` references `memories.id` — the self-reference that makes revision a
    chain — and a foreign key is enforced both ways, so each deleted row makes Postgres ask "does
    anything still point at this?"; with no index on the referencing column, each question is a
    table scan. Measured: 0.35 s at 5k rows, **11.14 s at 20k** (4x the rows, 32x the time) against
    21.7 ms and 83.7 ms with a partial index on `superseded_by IS NOT NULL`. Migration `0013`
    adds it. Nothing in 5.1–5.4 could have surfaced this: every test until now worked on tens of
    rows, where the scan is free. And deleting a run is an ordinary operation — a cancelled
    experiment, a cleanup, a deletion request — not just a benchmark's tidy-up.
  - **The leakage check is deliberately asymmetric.** "Every row returned belongs to this agent"
    is the weak half; the half that matters asks for another agent's row **by primary key**, all 16
    agents against each other. The repository's constructor-scoping is what makes that structurally
    hard to break.
  - **The replay check re-runs every round**, and the event generator is deterministic in
    `(round, seed)` for exactly that reason — one that produced different events the second time
    would make the check meaningless rather than failing it.
  - Two substitutions, stated in the harness output: the scorer is the budget-exhausted heuristic
    (so that path finally runs at scale) and the embedder returns fitted synthetic vectors rather
    than running fastembed, which at 130 s for 50k texts would dominate a storage number.
    Reconciliation is off for the same reason — one model call per candidate. Judgement quality is
    therefore untested here; it is an eval, and belongs with Phase 8's.
  - A miniature version of the same invariants runs in `make check`, sharing the harness's
    generator so the gate protects what the harness measures.
- 5.4 Write path (`app/domain/events.py`, `app/memory/write.py`, `app/agents/reconcile.py`,
  `BatchImportanceScorer`, `app/services/memory.py`, two new prompts, `reconcile` added to the
  task registry). A round's events become per-agent memories: audience, compression, importance,
  reconciliation, one transaction.
  - **The audience rule is a pure function in `domain/`.** It is the most security-like decision
    in the system and it fails silently — an agent acting on a rival's private message is
    indistinguishable from an agent inferring well, and no test of behaviour catches it. Being a
    total function of event and roster, it can be exhausted by tests rather than sampled. Every
    branch intersects with the roster, so an event naming an absent agent cannot conjure one and a
    fork with a smaller roster stops delivering to the agents it dropped.
  - **Compression is deterministic, not a model call.** The event already carries a one-sentence
    summary, so producing an observation is a change of grammatical person — the actor reads its
    own move as "I did this", which is what lets it tell which of sixteen actors it is. A model
    call there would buy nothing and cost determinism, and determinism is load-bearing: the dedupe
    key hashes this text, so unstable rendering makes a replayed round write duplicates. Entity
    names survive verbatim (an observation reading "a competitor" can never be reconnected to the
    entity Phase 4 canonicalised); the event id travels in `source_event_ids`, not in the prose,
    where it would be embedded as if it were meaning.
  - **Importance is one call per `(round, archetype)`** — the exit criterion, now a property of one
    function with a test that counts calls. Identical sentences collapse within an archetype's
    batch, so two buyers seeing one public event is one question, not two.
  - **The batch alignment check is the most important gate here.** A model that merges two similar
    observations or drops a dull one shifts every later score onto the wrong memory: not a
    misjudged memory but a *confidently mislabelled* one, undetectable downstream. The scorer
    requires exactly one entry per observation and quotes the mismatch back as a repair — and the
    degraded fallback must be the right length, or the caller's `zip` raises and a bad score
    becomes a failed round.
  - **Reconciliation is skipped when there is nothing to reconcile.** No embedder, no reconciler,
    or no neighbour within 0.35 cosine all mean the same thing, and all are cheaper to answer in
    code than with a model call — so round one makes no reconciliation calls at all. The threshold
    comes from 5.3's measured geometry: closer than a typical nearest neighbour (0.30) and well
    inside the 0.49 median between unrelated sentences.
  - **UPDATE and DELETE close rather than delete**, so round 3 stays answerable after round 4
    corrects it; the difference between them is recorded, not structural — the world changing is
    `merged_into`, the agent having been wrong is `contradicts` — and the reason is stored in
    provenance, because a decision with no reason is unauditable and this is the subsystem most
    likely to be quietly wrong.
  - **Three deliberate asymmetries.** Unsure means ADD, since a near-duplicate costs a row while a
    wrong NOOP discards what the agent saw. A replacement must name what it replaces — UPDATE
    without a target is repaired, not silently downgraded to ADD, which would leave the agent
    holding both prices while the logs claimed otherwise; the model answers with a bounded index
    into the list it was shown, so the writer only ever gets the id of a real candidate. And
    closures apply only to rows actually inserted: redoing one on a replay would push `valid_to`
    into a round where nothing was being replaced.
  - **One transaction per round**, driven by a test whose reconciler raises mid-round and then
    checks the round left no trace. The writer never commits; the service owns the boundary.
  - **An exhausted budget degrades to ordered memory, not flat memory.** Both model-backed steps
    catch `LLMError` — a different failure from a model that answered badly, which the structured
    caller already repairs. Importance falls back to a crude heuristic whose purpose is *ordering*,
    since retrieval ranks on importance and a flat 5 removes the signal; the reason says
    "heuristic", so the inspector shows which memories a model weighted.
  - 50 new tests (41 unit, 9 integration). Two of them were initially vacuous and said so: a
    reconciliation test whose double returned near-orthogonal vectors exercised no reconciliation
    at all, and a NOOP test asserted a decision that cannot happen on round one.
- 5.3 Index & query engineering (`alembic/versions/0012_memory_indexes.py`,
  `scripts/index_bench.py`, `scripts/synthetic.py`, `MemoryRepository.nearest()`,
  `tests/integration/test_memory_retrieval.py`). The subphase asked which `ef_search` to pick;
  the measurement answered a bigger question, so the deliverable is one index, not two.
  - **No HNSW index, and that is the finding.** Every retrieval is scoped to one agent, which at
    50k rows is ~2,200 open memories — so the candidate set is thousands, not fifty thousand, and
    Postgres orders it **exactly in 1.1 ms (p95 1.2 ms)** against an exit criterion of 150 ms. An
    HNSW search cannot filter as it walks its graph, so under that filter it returned **recall
    0.068** at `ef_search=20`, 0.41 at 160, and 0.73 at 640 while being *slower* than the exact
    scan. `ef_search` caps at 1000, so no setting fixes it. Unfiltered — the case the index is
    built for — reaching 0.90 recall cost 3.4 ms against 6.1 ms exact: a 1.8x speed-up in exchange
    for a tenth of every answer, 56 MB, and a rebuild obligation.
  - **GIN *is* created, and the contrast is the lesson.** On a selective term it takes keyword
    search from 1.3 ms to 0.3 ms for one agent and 6.4 ms to 0.3 ms across a run, for 3.9 MB — and
    the planner uses it when the term is rare and declines it when it is in every row. Postgres
    has statistics for a `tsquery` so its cost model chooses correctly; it has no way to know a
    filter will discard most of what a vector index returns, so it chooses HNSW when it should
    not. A well-behaved index can be left to the planner; a badly-behaved one must be kept out of
    its reach.
  - **Hence an optimisation fence in the one query that matters.** `nearest()` restricts to the
    namespace inside `WITH ... AS MATERIALIZED`, so ordering can only run over this agent's open
    rows. Unnecessary today, but it means adding HNSW later for the unscoped search cannot quietly
    degrade per-agent retrieval — the failure mode being not slowness but fluent, confident,
    differently-wrong behaviour from an agent reading a twentieth of its memory.
  - **The corpus had to be built to a measurement before any of this meant anything.** Real
    `bge-small` vectors sit in a narrow shell — all pairs p1 0.304, median 0.492, p99 0.688 over
    135 real sentences — not spread out like uniform random vectors, where every top-10 is obvious
    and recall numbers flatter the index. `scripts/synthetic.py` reproduces that distribution
    (median 0.504) and prints its own statistics beside the real ones on every run.
  - **Two benchmark bugs, both caught by instrumentation rather than inspection.** An index
    leaked between sections and produced an "exact scan" of 140,000 vectors in 1.2 ms — about
    128 GB/s, which is the only reason it was noticed; and several `recall@10 = 1.000` rows turned
    out to be the planner declining the index rather than the index succeeding. Every vector index
    is now dropped in one place, each baseline asserts its own plan, and the sweep reports which
    plan it got.
  - **A real bug in the write path, found by a test that needed a bigger corpus.**
    `MemoryRepository.add()` built a single multi-row `INSERT`; Postgres caps bind parameters at
    32,767, so with 17 columns it failed above 1,927 memories with a driver error naming neither
    the limit nor the caller. Now chunked at 1,000 rows inside the caller's transaction.
  - **And a test that proved nothing.** The first "retrieval stays exact with HNSW present" test
    ran on 300 rows, where Postgres never picks the index anyway. Its companion now asserts the
    planner *would* have used the index without the fence; the corpus sits at 2,500 because the
    plan flips between 1,000 and 2,000.
  - Also: `halfvec` ranking must be checked against `halfvec` arithmetic, not float64 — the two
    disagreed at position 7 where the true gap was 2.4e-5 and half precision carries 6e-5. And a
    raised `maintenance_work_mem` needs a matching `/dev/shm`: a parallel HNSW build failed with
    "No space left on device" on Docker's default 64 MB, so `shm_size: 1gb` is now set.
  - `make bench-index` reproduces all of it; 9 new integration tests.
- 5.2 Embedding service (`app/memory/embeddings.py`, `app/infra/repositories/embedding_cache.py`,
  `scripts/embedding_bench.py`, `scripts/reembed.py`, `docs/notes/05-memory-storage-and-write-path.md`).
  A content-addressed cache in front of the existing fastembed wrapper, a benchmark, and the
  re-embedding tool written before it is needed.
  - **fastembed already returns unit vectors** — measured, norm 1.000000 for a one-character text
    and a 900-character one. Normalisation stayed in the encoder anyway: the guarantee is "every
    vector leaving an `Embedder` has norm 1", which is what makes cosine distance and inner
    product the same ranking, and it has to survive a model swap to one that does not normalise.
    The existing test double had to learn a dot product to keep testing it.
  - **Keyed by `(sha256 of the exact text, model)`.** A hash of the input is a fact about the
    input, so the cache cannot serve a stale answer. Deliberately *not* whitespace-normalised,
    unlike `dedupe_key`: two spellings are one memory but two model inputs, and folding them would
    serve one's vector for the other.
  - **Two savings, counted separately.** The store removes work repeated across rounds and runs;
    in-batch deduplication removes work repeated inside one call, which is the common case when
    sixteen agents compress the same event to the same sentence. `hits` and `deduped` are separate
    counters because one hit-rate number would hide which mechanism earned the saving.
  - **Measured, and it changed the write path's design.** 383 texts/s at batch 32 but only 165/s
    at batch 1 — the same work costs **2.3× more** handed over one text at a time, so a round
    embeds once for all sixteen agents rather than once per agent. 1,000 texts take 2.9 s cold and
    48 ms warm from Postgres (64×), which also settles that embedding belongs inline in the round:
    a round's ~50 observations cost ~140 ms, less than a single model call, so a background worker
    would add a queue and a "vector not ready" state to save a tenth of a second.
  - **What half precision costs, now rather than in Phase 6.** A `halfvec` round trip moves a
    vector's similarity with itself by a median of 2.4e-5 and at most 1.1e-4 — a reordering would
    need two neighbours closer than that, which is a tie, not a ranking. And a cache hit stores
    *exactly* what a miss would: the memory column is `halfvec` too, so `half -> float -> half`
    is a fixed point, tested rather than argued.
  - **A cache failure degrades instead of failing a round**, because the vectors are reproducible
    from the model — the same reasoning that already makes an unloadable model return `None`. A
    stored vector of the wrong width is dropped and recomputed rather than served, since one model
    name holding two encoders' vectors is a half-finished re-embedding, and serving it would push
    a 768-d vector at a 384-d column three layers away.
  - `scripts/reembed.py` is **resumable by construction** — it selects rows whose
    `embedding_model` is not the configured one, so interrupting it loses a batch, not the run —
    and it refuses a dimension change outright, because that needs a column migration and an index
    rebuild rather than a thousand failed rows. It is also the one tool that deliberately crosses
    every namespace, which is why it does not use `MemoryRepository`.
  - 28 tests (21 unit, 7 integration) and `make bench-embeddings` / `make reembed`.
- 5.1 Memory schema (`app/domain/memory.py`, `alembic/versions/0011_memory_layer.py`,
  `app/infra/repositories/memories.py`). Five tables — `memories`, `memory_links`, `beliefs`,
  `agent_core_memory`, `embedding_cache` — plus the vocabulary the write path will build and a
  repository that cannot read outside one agent's namespace.
  - **The scope is a constructor argument, not a method parameter.** `MemoryRepository(session,
    scope)` has no method that takes a run or an agent id, and every read goes through one
    `_scoped()` helper. Cross-agent leakage is the failure that invalidates every result the
    simulator produces — an agent acting on what a rival privately knew is indistinguishable from
    an agent inferring well — and it is silent when it happens. "Remember to filter by agent" is
    one forgotten `where` away from wrong output, so the filter is somewhere it cannot be
    forgotten. The cost is real: two agents means two repositories. That friction is the point.
    The property is tested the only way that means anything — a repository scoped to one agent
    asking for another agent's row **by id** and getting nothing back.
  - **Two clocks, because a memory store has to answer questions about the past.**
    `valid_from`/`valid_to` are rounds (world time: when the remembered thing was true);
    `ingested_at` is a timestamp (system time: when we learned it). Phase 7's revision closes a
    row rather than deleting it, so `as_of(4)` still returns what the agent believed in round 4
    after round 6 replaced it. An append-only store cannot distinguish "was true then" from "is
    true now", which is exactly how a 20-round agent ends up acting on stale prices.
  - **`halfvec(384)` over `vector(384)`**: 768 bytes a row instead of 1,536, which halves the HNSW
    index too — and the index staying in memory is what makes retrieval fast. The recall cost is
    5.3's measurement, not an assumption.
  - **No HNSW or GIN index in this migration.** Both are 5.3, after the bulk load: building HNSW
    before inserting 50k rows is slower *and* gives a worse graph. What is here are the two
    indexes a correctness property leans on — the `(run_id, agent_id, round)` namespace index and
    a partial index over open memories, which by round 20 are a minority of rows.
  - **The dedupe key deliberately excludes the round.** `hash(agent, sorted source events,
    normalised text)` — a replayed round recomputes the same key and must collide, which is what
    makes replay idempotent without the write path reading before writing. Insertion is
    `ON CONFLICT DO NOTHING` on the unique constraint rather than a prior `SELECT`, because two
    workers can both find nothing and both insert; the constraint is the only arbiter that cannot
    be raced.
  - Bounds live in both the domain object and the schema: text 1–2,000 chars (an embedding model
    truncates at 512 tokens, so a longer memory would be stored and never retrieved), core block
    ≤ 1,000 chars (a context budget, since it is in every prompt that agent sends), importance
    1–10, decay 0–1, validity that cannot run backwards, no self-supersede, no self-link. Both
    layers check because the domain object is what the write path builds and the constraint is
    what survives a caller who bypasses it.
  - FTS is a generated `tsvector` column rather than a trigger, so no code path can forget to
    update it; weighted even with one field so adding a reflection summary later is a migration
    rather than a re-weighting of everything already stored.
  - 45 tests (26 unit on the vocabulary, 19 integration against real Postgres and pgvector
    **0.8.6**): leakage, cross-run isolation, a link that cannot join two namespaces, double-write
    creating no duplicates, the past still answerable after a close, a 384-d `halfvec` round-trip,
    a wrong-size vector refused, and the generated column matching `discount` against
    "discounted".

### Phase 4 — World Builder & knowledge graph
- 4.6 Extraction evals (`tests/evals/test_extraction.py`, `scoring.py`, `cases/extraction.yaml`,
  `test_extraction_ablation.py`). Three hand-labelled scenarios, scored through the **whole**
  pipeline — chunking, the fan-out, relations, resolution with real embeddings, rules — because
  every stage can ruin a world independently.
  - **Entity identification F1 1.00** (P 1.00, R 1.00), type accuracy 1.00, rule-kind coverage 1.00
    on all three. That clears Phase 4's exit criterion of 0.8.
  - **Relation F1 0.80, floored at 0.5 rather than gated at 0.8.** The roadmap asks for a gate
    there and the measurement meets it, which is exactly why the gate is not set there: the same
    unchanged suite produced 0.83, 0.71 and 0.59 across three recordings on one model and 0.11 on
    another. With fourteen expected relations, two different decisions move F1 by more than a
    tenth, so a bar on the measurement flips on sampling rather than on regressions — and a bar
    fitted to today's figure cannot detect the regression it was fitted to. The floor catches a
    collapse; earning a real gate means more scenarios, not a tighter number.
  - **The eval found a prompt bug that 4.4 had recorded as a model weakness.** 4.4 noted relation
    extraction as the weak link after a live build produced one relationship for seven entities.
    True for both Gemini models, false for `gpt-oss-20b` on the same code — and the actual cause
    was the prompt: "do not infer ties the text gives no basis for", when a text almost never says
    "A competes with B" in those words. Stating that two companies selling to the same buyers *do*
    compete, with co-presence as the evidence, took relation F1 from **0.11 to 0.80**.
  - **And the entity version of the same bug.** Flash-Lite was missing every *channel* in one
    scenario — word of mouth, paid advertising, an agency network — at precision 1.00 and recall
    0.57. The type list named "channel" without saying what one is. A one-line gloss per type took
    that scenario to 1.00, which is the ablation's own finding applied as a fix.
  - **Ablations, both of which came out against the reasoning that produced them.** The closed
    type set was argued for on query hygiene; its larger effect is on identification itself —
    **0.94 with the list against 0.67 without** — and the sprawl is visible anyway, with the open
    arm minting `regulator` where the closed set says `regulation`. The evidence requirement,
    feared to suppress extraction, costs **no recall** and buys ten points of precision. Each arm
    is derived from the production prompt in code with exactly one thing removed, after a first
    attempt where the no-evidence arm differed in two ways and would have measured neither.
  - **Extraction now asks for determinism**: `run_structured` takes a seed, and the world-build
    calls use temperature 0 — reading facts out of a fixed text has one right answer. The
    corpus-wide calls also got a far larger output budget, because a reasoning model that runs out
    mid-thought returns an *unusable* completion rather than a truncated one.
  - **Choosing a recording model took three attempts**, each instructive: production's
    `gemini-3.8-flash` allows 20 requests a day; Groq's `gpt-oss-20b` has quota but intermittently
    spends its whole output budget reasoning and returns nothing, and one such failure silently
    records a scenario with no relations and scores it; and pinning by *provider* does nothing when
    the task's model already belongs to that provider. The suites pin by **model**.
  - Found by doing it: `make record t=tests/evals` re-records the whole directory, including Phase
    2's fixtures, whose κ and first-pass numbers are quoted in a note that would then describe
    recordings that no longer exist. They were restored from git; `tests/evals/README.md` now says
    to record one module at a time, and that a `cache_first` run calls providers without keeping
    the results — a suite that looks green and fails in CI.
- 4.5 Versioning and approval (`alembic/versions/0010_worlds.py`, `app/services/worlds.py`,
  `app/api/v1/worlds.py`, and a review screen in `platform/`). Approving a build stores a world;
  editing a world stores the next version and never touches the one that was edited.
  - **Only approved worlds are stored at all.** Before approval the draft lives in its build's
    checkpoint, which is the one place review can still change it; after approval it is a numbered,
    immutable row. That boundary means "a world is never used unreviewed" (PRD 4.5) stops being a
    rule anyone enforces and becomes a property of where the rows come from — `approved_by` is
    `NOT NULL` because there is no such thing as an unapproved row.
  - **Insert-only, enforced by its absence.** The table has no `updated_at`, the repository has no
    `update` method, and `(scenario_id, version)` is unique. The roadmap asks for immutability
    "once a run references them"; doing it unconditionally is stronger *and* cheaper, because it
    needs no knowledge of which runs exist. A `PATCH` returns **201** — it created a resource at a
    new id, and the version named in the path is still readable.
  - **One door to approval.** There is deliberately no `POST /worlds/{id}/approve`: approval
    resumes the Phase-3 interrupt and `POST /builds/{id}/review` is where that lives. Two paths
    into one state change eventually disagree about it. What approval *does* gained a step instead,
    and the build response now carries the `world_id` it created. Noted as a deviation from the
    roadmap's wording.
  - **Editing reuses the review merge.** `PATCH` runs the same `apply_review` the interrupt uses —
    field patches keyed by name, applied atomically or not at all — so an edit cannot behave
    differently depending on which door it came through. A refused edit is a 422 naming the reason;
    an empty one is refused too, because a version per no-op makes the history unreadable.
  - A test expectation of mine was wrong and the code was right: dropping an entity an edge points
    at does *not* break an invariant, because the merge cascades the edge away with it. So the
    `World` construction in the service is a backstop rather than the thing doing the work, and it
    stays because the merge is not its only caller.
  - **The UI is assembly, not design** (PRD 11.1): shadcn `Table`, `Input` and `Badge` composed
    into three editable tables, shared by the draft review screen and the world screen because the
    edit payload is the same shape for both. It posts only the fields that changed — whole rows
    would overwrite the evidence spans and folded aliases the screen does not show. Saving a world
    navigates to the version it created, which is the immutability made visible.
  - This Next version refuses to prerender a route that reads `params` outside a Suspense
    boundary; `loading.tsx` on each dynamic route is both the fix and the loading state the
    frontend practices ask for. Found by reading the error's own suggested options and the docs
    bundled in `node_modules/next/dist/docs/`, as `platform/AGENTS.md` instructs.
  - Verified live end to end: a scenario built, approved into **v1** (7 entities, 8 rules, every
    one still carrying its citations), then edited — **v2** holds the new confidence and summary
    with the evidence and provenance untouched, **v1** comes back unchanged, and both are listed
    and readable. All three pages serve over the real dev server.
- 4.4 Graph service (`app/memory/graph.py`, where PRD 12.1 puts it). The world's entities and
  relationships loaded into NetworkX, with the queries later phases need and a report on the
  graph's shape — surfaced on every view of a build, next to the contents a reviewer is approving.
  - **Each query is something a later phase would otherwise invent badly.** `neighbours` is who a
    persona can see and therefore who an action may target (Phase 9); `reach` and `distance` are
    the graph term in the retrieval score (Phase 6); `centrality` is how the scheduler decides who
    acts first when not everyone can (Phase 10); `communities` is how a report says "the incumbents
    moved together" instead of listing six actors (Phase 12).
  - **Directed truth, undirected questions.** `regulates` is not symmetric so the graph keeps
    direction, but reachability, centrality and community are asked about *influence*, which flows
    both ways along an edge — a supplier is affected by its customer. Those read an undirected view
    of the same edges rather than a second graph free to disagree.
  - **Betweenness rather than degree**, and the live world shows why: the market touches three
    entities and is the busiest node by degree, while scoring **zero** betweenness because every
    pair it joins is already joined another way. Nothing routes through it. What carries the
    structure is whichever entity is some other entity's only way in.
  - **Cached by content fingerprint, not by world version.** The roadmap's pitfall is a stored
    graph drifting from the world it came from; a version number is a promise someone has to keep,
    while a hash is a fact. Change an entity and the key changes, so the old graph is unreachable
    rather than stale — and a draft mid-review caches correctly without having a version at all.
    Only the fields the graph reads are in the key, so rewording a summary does not rebuild it.
  - **Findings, never errors.** Every check describes a world that could legitimately be that
    shape — an unregulated market is legal — so the report puts the question to a reviewer rather
    than refusing the build, which is the contract the approval interrupt already has.
  - **Its first live run found a real extraction problem.** The scenario that produced 7 cited
    entities produced **one** relationship: 6 components, 5 entities connected to nothing, density
    0.024, betweenness zero everywhere. The log says `uncited=0`, so nothing was dropped for a bad
    quote — the model simply proposes almost no ties. Relation *recall*, not the citation
    requirement, is the weak link, and 4.6's evals are where that gets measured and fixed.
  - Reading that live build also found a 4.2 gap: items dropped for having no locatable quote were
    logged and kept in state but never returned over HTTP, which makes "named rather than silently
    discarded" untrue for anyone outside the process. `uncited` is now on the response.
- 4.3 Entity resolution (`app/agents/resolution.py`, `app/memory/embeddings.py`). Four stages,
  cheapest first: **normalise → block → guard → embed → merge**, each allowed to say no so the
  next never runs. Embedding is the only step with a cost, so nothing reaches it that a string
  comparison could already have settled.
  - **The threshold was measured, not chosen, and the measurement changed the design.** Cosine over
    short names is dominated by shared domain rather than identity: `bge-small` scores "labour
    ministry" against "finance ministry" at **0.779** — *above* a genuine duplicate pair in the
    same table ("labour ministry" vs "Labour ministry payroll data regulation", **0.773**). No
    threshold separates those, so a threshold cannot be the decision. What separates them is
    whether one name's words contain the other's, which is now a hard precondition. The embedding
    then confirms the containment is not coincidence — "market" sits inside "Indian SMB market"
    at 0.720 and is refused.
  - **Adding summaries to the embedded text made it worse**, also measured: two unrelated
    companies described as "takes part in this market" scored 0.748 while a true duplicate pair
    scored 0.780. Extraction writes formulaic summaries, so the formula dominates. Names only.
  - **Blocking keeps it from being quadratic**, and its failure is silent: a pair that lands in no
    common block is never compared and nothing says so. The key is any shared word, deliberately
    loose. One instance is written down as a test — a name with no word long enough to block on
    ("HR") is never a candidate at all.
  - **Two over-merge paths were found by tests, both of which would have deleted an entity.**
    Short tokens were dropped from the containment check, so "Acme HR" reduced to "Acme" and was
    contained in "Acme Payroll" — the short word was the whole difference. Blocking and comparing
    now use different token sets. And the exact-name fold ran *before* the type guard, so a company
    and its product sharing a name were merged; it now keys on name **and** type.
  - **Merges are logged and reversible**: a `MergeRecord` keeps the folded entities *whole*, not
    their names, because restoring one means putting back its type, summary, confidence and
    citations. Refused pairs are recorded with their scores too — "what did it nearly merge" is
    the question asked of a resolution step that got something wrong.
  - **The embedder is local, lazy and fails soft** (`fastembed` on onnxruntime: no torch, ~70 MB,
    no quota). If it cannot load, callers get `None` and degrade — resolution folds names only —
    which is what lets `embeddings_enabled` default to **on**. `/readyz` now asks the embedder
    instead of reporting the flag, because "configured" and "loaded" are different facts.
  - **A live build found two more defects.** An entity listed its own name among its aliases, and a
    same-name mention merge was recorded as a resolution decision — both from overlapping chunks
    finding one company twice under one spelling. That is two citations for one entity, not
    something a reviewer needs to undo.
  - Verified live end to end: the scenario that motivated this subphase now resolves 9 extracted
    entities to **7**, folding "Indian SMBs" into "Indian SMB market" at 0.890 with all three
    citations kept — while "Acme HR", "Acme Payroll", "Beta Payroll" and "Gamma Payroll" are not
    merged, and are not even compared.
- 4.2 Extraction pipeline (`app/agents/chunking.py`, and the world-build graph rebuilt around it).
  Seed documents are chunked, entity extraction fans out one branch per chunk, and every extracted
  item carries a span in a named document that can be read back.
  - **Why chunk at all: recall, not context limits.** Gemini Flash would swallow a seed document
    whole. Asked for every entity in four thousand words it returns the ones at the beginning and
    the end; asked about eight hundred it returns them all. Chunking trades one call for several in
    exchange for not having to trust a long-context recall curve.
  - **The chunking choices.** Paragraph-first, because blank lines are the author's own topic
    boundaries and therefore free semantics — no model call, no similarity threshold. Sentences
    only when one paragraph exceeds the budget on its own. A *token* budget, estimated with the
    same four-characters-per-token rule the rate limiter bills against. Overlap in whole sentences,
    so a fact stated across a boundary is visible to both sides; the duplicate extractions that
    causes are free, since resolution folds them and keeps both citations.
  - **Offsets are absolute within the document, never within the chunk.** Change the budget and
    every boundary moves, but "characters 1,204 to 1,251 of the seed document" is still the same
    sentence. Chunks are *sliced* from the document rather than re-joined from their paragraphs,
    which is what makes an offset into one an offset into the other plus a constant.
  - **Only entity extraction is chunked**, and the asymmetry is the point: an edge needs both of
    its endpoints in view at once, and chunking is precisely what takes them out of view, so
    relations and rules read the whole corpus. Entity recall degrades with length; relation recall
    degrades with *truncation*.
  - **Provenance is attached, never asked for.** The model quotes; the code locates the quote.
    A model asked for a chunk index will supply one and it will be plausible.
  - **An item whose quote is nowhere in the text is dropped, per item, and named in `uncited`.**
    This started as a batch-level semantic check and that was wrong twice over: one bad quote in
    eight rejected the batch, and the repair is a fresh generation, so the seven already-right
    entities might come back different or missing. Paying for two repairs to lose good extractions
    is a poor trade against dropping the one item nobody can cite. The prompt still demands
    verbatim quotes; 4.6's ablation can measure whether asking twice would have helped.
  - **Draft shapes are now separate from world shapes.** `DraftEntity` is the output contract a
    prompt is given and contains only what a model can honestly produce; `Entity` adds the aliases
    resolution folds and the provenance the pipeline locates. A field in the contract is an
    invitation, and `aliases` had been in the extraction contract since 3.2 for no reason.
  - **Four channels have now taught the same lesson.** The chunk fan-out meant `uncited` could not
    be replace-on-write, and `status` turned out not to belong to a branch at all. `extracted` is a
    staging channel keyed by `(name, doc, chunk)` — the name **as written**, because normalising
    there would let a reducer decide which spelling survives, and that is resolution's decision,
    made on confidence.
  - **A live build found the merge/evidence subtlety.** Resolution unions the provenance of the
    spellings it folds, so a surviving entity can hold a span whose words are not its own single
    `evidence` string. Nothing is lost — the offsets are absolute, so slicing the document yields
    each mention's own words — and the right response was to write the rule down (the span is the
    authority) rather than make the merge throw a citation away.
  - **A property test found a real packing bug.** Chunk size was checked by adding two floored
    token estimates, which under-counts by up to a token per piece, so a chunk packed out of many
    short paragraphs drifted over the budget a token at a time. It now measures the candidate chunk.
  - Verified live on a scenario with two seed documents: three chunks, **8 entities and 9 rules,
    every one cited**, eight of nine rules `code`-enforced, spans in `scenario`, `doc_1` and
    `doc_2` all reading back as their quotes. It also showed what 4.3 is for: "Indian SMB market"
    and "Indian SMBs" are the same thing and normalisation cannot fold them.
- 4.1 Domain schemas (`app/domain/world.py`). `AgentProfile` and `World` join the three extraction
  shapes, and the invariants that were comments in Phase 3 are now checked on construction.
  - **The invariants are the deliverable**, and each one is a bug that would otherwise surface
    halfway through a twenty-minute run: entity names unique *under normalisation* (two spellings
    means every retrieval splits its evidence between them), no relationship pointing at a name
    that is not in the world, no self-loops, no agent trusting an id that does not exist — the same
    defect as a dangling edge wearing different clothes — and no world with zero entities, since a
    run over one cannot produce a finding.
  - **Identity is the normalised name, not a surrogate id.** Entities arrive from text, so two
    mentions of one company are one entity or two depending on spelling; a uuid would let both
    exist and look correct. Resolution folds the spellings and `World` refuses to hold the
    duplicates — the same rule stated once as a transformation and once as an invariant.
  - **An archetype decides what a persona may do.** `ARCHETYPE_ACTIONS` is the PRD 6 roster as
    code, and `AgentProfile` validates its own action set against it, so "an agent cannot emit
    anything outside its own action set" holds by construction rather than by the referee
    remembering to check. `wait` is universal: the loop needs a legal no-op, and 3.6's live round
    showed that an agent with nothing to go on waiting is the honest answer.
  - **Closed sets for traits and resources too.** A trait nothing reads is decoration, and the
    `budget`/`capacity` rules are arithmetic over exactly these three resources — a free-form bag
    would have arrived full of whatever the first extraction prompt felt like putting in it. The
    same reasoning is why `attrs{}` (PRD 5.1) is *not* here yet: nothing reads or writes it.
  - **Property tests, not just examples** (`hypothesis`, new dev dependency). The interesting
    inputs for objects built out of arbitrary extracted text are the ones a test author would not
    invent, so the invariants are asserted over generated names: an edge holds *if and only if*
    both endpoints are entities, no fraction outside [0,1] is ever accepted anywhere, an entity
    cannot be duplicated however its name is spelled, every archetype accepts its own actions and
    no others, `normalise` is idempotent and case-blind, a legal suffix never changes which entity
    a name refers to, and any valid world survives a JSON round trip.
  - One named `Fraction` type now covers every confidence, strength, trait and trust weight, so the
    `[0, 1]` rule is stated once. It was checked against the recorded fixtures before landing: the
    alias resolves to the same JSON schema, so the rendered prompt contracts — and therefore the
    response-cache keys — are byte-identical, and all 38 evals still replay with zero provider calls.

### Phase 3 — LangGraph core: durable orchestration
- 3.6 Fan-out and fan-in (`app/agents/graph/round.py`). The simulation round, as orchestration
  only: `plan_round` → one `Send` per agent → a deferred `resolve_round` → the next round or the
  end. What a turn *contains* is Phases 7 and 9, so the turn is an injected function with a thin
  default — one model call, one event — and the real one arrives without this file changing.
  - **Two of 3.1's channels were wrong, and the fan-out is what proved it.** `pending_actions` was
    replace-on-write, which LangGraph refuses outright once sixteen branches write it in the same
    super-step; it is now keyed on `(round, agent_id)` with the first write winning, which is both
    order-independent and replay-safe. `tokens_spent` was worse: a forward-only maximum over
    per-branch spend would have recorded the largest single turn and called it the round's cost. It
    is now reconciled once per round from the ledger by the fan-in — which is a decent argument for
    having a fan-in node at all. The lesson behind 3.0's reading question turned out sharper than
    the question: the danger is not that a missing reducer fails, it is that the *wrong* one
    succeeds and loses data quietly.
  - **Event ids are derived from `(run, round, actor)`, never generated.** `append_unique` can only
    protect the feed if a replayed round produces the same ids; a `uuid4()` would turn every
    recovery into a second round's worth of history. A test rewinds to the checkpoint in front of
    the fan-out and re-runs it: all three branches execute again — the call count proves it — and
    the feed is still three events.
  - **`defer=True` measured rather than assumed.** With equal-length branches a plain fan-in and a
    deferred one are identical, because Pregel's super-steps are already a barrier — so the
    comparison needs the asymmetry a real round will have. On a short branch and a long one, the
    plain fan-in ran **twice**: once on two of three results with the long branch still unfinished,
    then again afterwards, by which point its own first output was in the state it read back. That
    is how a referee counts a round twice. The deferred one ran once, with everything.
  - **Concurrency is the router's business.** The graph is compiled with no `max_concurrency`: two
    queues in series would be worse than one, since the graph knows nothing about RPM, TPM, daily
    quotas or which provider a task will fail over to.
  - **The exit criterion, live.** A full 16-agent round against Groq's 8,000 TPM bucket: 16 calls,
    11,740 tokens, **32.1 s**, zero retries, zero failovers, and no 429 reaching the caller. The
    first eight returned within three seconds and the rest arrived about six seconds apart as the
    bucket released them — nothing in the graph throttled anything.
  - **And the live round produced a worthless simulation, correctly.** Fourteen of sixteen agents
    answered with the same sentence, because every branch got the same empty situation and an
    `agent_id` of `agent_7`, which says nothing about who they are; the prompt's *When you do not
    know* clause told them to wait and they all waited. Sixteen identical agents are one agent run
    sixteen times. The orchestration is done and the content is absent, which is precisely the
    split Phases 7 and 9 are for.
  - `RunConfig` gained the agent roster, since a comparison in which one side had an extra agent
    would not be a comparison.
- 3.5 Time travel (`app/agents/graph/timetravel.py`). `GET /builds/{id}/checkpoints` lists every
  point a build could restart from, and `POST /builds/{id}/fork` starts a second build from one of
  them with changed inputs. Generic over any graph, because the comparison engine will fork runs
  rather than builds.
  - **A checkpoint describes the moment *before* a node runs**, so forking at one re-runs that node
    and everything after it, and nothing before it. Measured on the world build: forking at rule
    derivation costs **one** model call where re-running the scenario costs four. That ratio is the
    argument for the whole mechanism — on free-tier quotas, comparing two interventions by running
    both from the top costs twice, while forking at the point they differ costs the difference.
  - **A fork is a new thread, not a branch of the old one.** LangGraph can branch a thread in place
    by pinning `checkpoint_id`, but then one `thread_id` names two divergent lineages and neither
    side of an A/B has an address. So the source checkpoint is copied under a new id — with *every*
    channel version, so the new thread owns its own rows and does not read through to its parent.
    An integration test deletes the source thread outright and reads the fork back afterwards.
  - **It is also the only way to change a write-once channel.** `SimState.config` refuses a second,
    different value by design, so an intervention cannot be introduced by updating state mid-run;
    it has to be introduced at the moment the state is copied. That is what makes this Phase 11's
    mechanism rather than a debugging convenience.
  - **A live fork found a real bug.** Overriding a channel wrote the value but not a version, and a
    channel with no version does not exist as far as the graph is concerned — so the write was
    silently discarded and the fork came back claiming no parentage. It surfaced because the build
    being forked predated the `forked_from` channel, which is precisely the schema-evolution case a
    fixture would not have produced. Overrides now carry a version; plain state channels are not
    triggers (`branch:to:<node>` channels are), so bumping one cannot schedule a node.
  - **Lineage lives in state, not in checkpoint metadata.** Metadata belongs to one checkpoint, so
    the next node writes one without it; a lineage that disappears after one step is not a lineage.
  - Also found: the saver's own `aput` indexes `checkpoint_ns` rather than defaulting it, unlike
    everything that goes through the graph, so the fork spells the root namespace out.
  - Verified live end to end: the same scenario forked before rule derivation with free pricing
    instead of 999 INR per seat kept the four extracted entities and produced different rules —
    "must be offered at zero subscription cost" against "offers its service at 999 INR" — for one
    model call, with the original still waiting for its own review.
- 3.4 Human-in-the-loop approval (`app/domain/review.py`, `app/services/world_build.py`,
  `app/api/v1/builds.py`). `await_approval` became a real `interrupt()`, and a build became a
  durable object that happens to be blocked on a person: `POST /scenarios/{id}/build` runs the
  pipeline and stops, `GET /builds/{id}` says what is being asked, `POST /builds/{id}/review`
  resumes it with `Command(resume=...)`.
  - **The pause is two nodes, not one.** `await_human_approval` suspends; `apply_review` merges
    what came back. Suspending and merging are different jobs, and only the second has anything to
    decide — which also means a reviewer's decision is visible in state between the two.
  - **Edits are merged, never substituted.** A review posts *fields*, keyed by the keys the
    interrupt payload listed; everything it does not name survives, including the evidence spans
    and the aliases resolution folded in. Accepting replacement objects would have let a review
    screen silently drop the half of the draft it never rendered — and a lost evidence span is a
    citation the Phase 12 report can no longer make.
  - **A round is atomic.** An unknown key, a rename onto another entity's name, an edge pointed at
    itself: anything refused refuses the whole round, and the build comes back for another look
    with the reasons attached. A half-applied round leaves the reviewer reading a draft that is
    neither what the model produced nor what they asked for. Refused rounds are recorded too — an
    audit trail that hides refused attempts is a worse audit trail.
  - **Deleting an entity deletes its edges**, recorded as `cause: cascade` rather than as three
    deletions a human asked for. Renaming one repoints them. These are resolution's own rules,
    applied to a human instead of to a model.
  - **The audit timestamp is stamped outside the graph**, in the service, and travels into the
    checkpoint with the resume value. A node that read a clock would record a different instant
    every time it was replayed, which is the one thing an audit entry must not do. For the same
    reason entry ids are `rev1`, `rev2` — derived from position in the history — so a replayed node
    writes something byte-identical and the append-only channel deduplicates it.
  - **`status` is not the pause.** Whether a build is waiting is read from the checkpoint's pending
    interrupt, not from a field a node might not have written yet; `status` records decisions
    already taken. Two sources that can disagree would eventually disagree.
  - **A checkpointer is not optional, and the failure is silent.** Compiled without one the graph
    still pauses and still reports what it wants — it simply cannot be resumed
    (`Cannot use Command(resume=...) without checkpointer`). The extraction is paid for and thrown
    away, exactly the waste `exit` durability buys in 3.3. A test pins it.
  - The application now opens the checkpointer over a **connection pool** rather than
    `from_conn_string`'s single connection, which the saver serialises behind one lock: two builds
    suspending at once would otherwise queue behind each other. It opens without waiting, so the
    API still boots with the database down.
  - Verified live, not only against a scripted model: a real Gemini build of the HR-tech scenario
    suspended, took a rename plus a deletion (the edge following the rename, as `cascade`), refused
    a round that renamed one entity onto another, approved on the third round and then answered 409.
    One thing the live run showed that a fixture never would: extraction names entities
    *descriptively* — "new AI HR-tech startup", not "Acme HR" — so the keys a reviewer is handed are
    only as good as those names. Phase 4's extraction evals own that; renaming is the reviewer's
    remedy until then.
  - Found while wiring the tests: the integration fixtures truncated LangGraph's tables but only
    *created* them inside `test_checkpointing.py`, so running any other integration test against a
    clean database failed in teardown. Creating them is now part of the shared schema fixture, the
    same pairing `make migrate` has.
- 3.3 Checkpointing and recovery (`app/agents/graph/checkpointer.py`). `thread_id = run_id`, in the
  application's own database, with `AsyncPostgresSaver`.
  - **The checkpointer speaks psycopg while the app speaks asyncpg**, so the DSN is translated in one
    place rather than duplicated as a second setting — one URL stays the source of truth.
  - **LangGraph owns its own tables** (`checkpoints`, `checkpoint_writes`, `checkpoint_blobs`),
    created by `setup_checkpointer`, not by Alembic: our migrations own our schema, and a framework
    upgrade should not have to be expressed as one of our migrations. `make migrate` runs both.
  - **Durability measured, not guessed** (`make bench-durability`, 20 trivial nodes — almost pure
    overhead, so an upper bound):

    | mode | median | vs `exit` | per node |
    |---|---|---|---|
    | `sync` | 22.1 ms | 5.4× | 0.90 ms |
    | `async` | 19.2 ms | 4.7× | 0.75 ms |
    | `exit` | 4.1 ms | 1.0× | — |

    A real node makes a model call (0.7–4 s), so `sync` costs well under 1% of a round. Runs
    therefore default to `sync`: the alternative trades a lost round against a millisecond.
  - **The crash test actually kills a process.** A child process runs a five-node graph whose nodes
    perform real idempotent writes and `SIGKILL`s itself mid-node — no exception, no cleanup, no
    flush. The parent resumes the same thread and gets:
    `resumed from ('step_2',)` — the node that died — with 5 steps completed and **exactly 5 side
    effect rows**. The killed node's write had already landed, and on resume the tool-call log
    replayed it (`tool.replayed round=2`) instead of repeating it. Checkpointing recovers the run;
    Phase 2.3's idempotency keeps the world consistent. Neither is sufficient alone.
  - A companion test kills a run under `exit` durability and shows there is nothing to resume from —
    the work was done and cannot be proved.
- 3.2 First graph: the world-build pipeline (`app/agents/graph/world_build.py`), five nodes rather
  than one function — `extract_entities → extract_relations → resolve_entities → derive_rules →
  await_approval`, with a conditional edge to `request_clarification`.
  - **Routes on extraction quality.** Nothing extracted, or a majority of entities the text barely
    supports, stops and names what was unclear instead of building on a guess — a world built on a
    guess is worse than no world, because everything downstream treats it as fact.
  - **Relations are constrained to extracted entities** via a 2.2 semantic check, so the model
    cannot invent nodes by naming them in edges; an invented endpoint is repaired, not accepted.
  - **Resolution is deterministic and reversible**: duplicate spellings fold by normalised name
    (`Acme Inc.` = `ACME` = `acme corporation`), the most confident spelling survives, the others
    become aliases the review screen can show, and relationships are repointed — dropping any edge
    that folds into a self-loop. Embedding-based resolution is Phase 4, where over-merging two real
    competitors starts to matter.
  - **Node caching** (opt-in, off by default) memoises extraction, so iterating on rule derivation
    costs nothing; production must re-read the scenario, since it may have been edited.
  - `await_approval` marks the state and ends; 3.4 turns it into a real `interrupt()`.
- 3.2 two findings:
  - **Graph state now holds plain dicts, not Pydantic instances.** LangGraph warned it will refuse
    unregistered types from checkpoints in a future version. A serializer allowlist would have to be
    threaded through every checkpointer and cache, so state stays msgpack-native instead — which is
    what 3.1 said state was for. A test serialises state with `allowed_msgpack_modules=None` (the
    strict future default) to lock it.
  - **"Nothing found" must be stated, not inferred.** The extraction models defaulted their list to
    empty, so a reply answering a different question parsed as an empty world. The key is now
    required (it may be empty), and a wrong-shaped reply is repaired. This surfaced because a test
    helper rebuilt its stub per sampling combination and silently restarted the script — the stub is
    now one per model, as a real provider is.
- 3.1 State design (`app/agents/graph/state.py`). LangGraph checkpoints after every node and
  *replays* nodes after a crash or a fork, which dictates the whole design:
  - **Reducers are replay-safe by construction**: events append-only and **deduplicated by id**
    (a replayed round produces the same feed, not a doubled one), metrics merge per key, and the
    round and token counters are forward-only so a replayed node cannot rewind a run.
  - **Run config is a write-once channel**: the same value may be written again (a replay), but a
    *different* seed, model or prompt version raises. An A/B comparison is only meaningful if nothing
    but the declared intervention can drift (PRD 11.1).
  - **State holds references, not bodies.** Every byte is written to Postgres on every node, so the
    graph carries event ids while payloads stay in their own tables. A test asserts a full 20-round,
    16-agent state stays under a 256 KB budget — it measures **29.6 KB** (320 event refs) — and a
    second test pins the `EventRef` shape, since the failure mode is a payload creeping into state.
  - `StateUpdate` (all keys optional) expresses the single-responsibility rule as a type: a node
    returns only the channels it owns.
  - A test compiles a real `StateGraph` and asserts LangGraph actually applies our reducers —
    reducers that the framework ignores would be decoration.
  - Gotcha worth the test it got: LangGraph's node protocol is `__call__(self, state: StateT)`, so a
    node's first parameter must be **named** `state`. Naming it `_state` still runs, but fails type
    checking with an unreadable overload dump.

### Phase 2 — One agent, done properly
- 2.5 fix (found by CI, not by the local suite): **a replay must not depend on credentials.**
  `candidates()` filtered the failover chain by which providers had API keys. While recording, Gemini
  hit its 15 RPM limit on one judge call and the router failed over, so that response was keyed to
  Groq. CI replays with no keys at all — Groq was therefore pruned from the chain, and its own
  recording became unreachable: `CacheMissError` on one of fifty fixtures.
  The chain is no longer pruned by credentials; an unconfigured provider is skipped *after* the cache
  check and reported in the route as `provider_not_configured`, like any other skip. A replay
  contacts nobody, so credentials have no business deciding which recordings are visible.
  Regression test replays a fallback-keyed recording with both keys unset.
- 2.5 Eval harness, and the first real agent to point it at:
  - **The importance scorer** (`app/agents/importance.py`) — Phase 5's memory write path needs
    exactly this, scored per archetype rather than per agent so the write path stays affordable.
    One structured call, a tight output model, two semantic checks, a neutral fallback.
  - **15 golden cases** as YAML, graded in **bands** rather than exact scores: "a buyer treats a 44%
    price cut as action-changing" is a claim about behaviour, while demanding exactly 8 tests luck.
  - **A calibrated judge** (`tests/evals/judge.py`): explicit rubric, chain-of-thought before
    verdict, **rotated option order** to expose position bias, and a different model family than the
    generator (enforced in the registry). Cohen's κ against 20 hand labels gates whether its scores
    count: below 0.6 they are reported and ignored.
  - **`FileCacheStore`**: recordings as committed files, because the Postgres cache is per machine
    and CI starts empty — this is what makes "evals cost zero tokens" true off the laptop too.
  - `make eval-agent` prints a scorecard; CI replays the fixtures, so a prompt or agent regression
    fails the build like any other bug. `make record` refreshes against live providers.
- 2.5 findings — the first live run paid for itself:
  - **First-pass rate was 0.73, and the cause was my prompt.** Dumping `model_json_schema()` into
    the instruction invited schema-shaped replies (`{"properties": …, "required": …}`) *and* leaked
    the class docstring, written for developers, into the model's instructions. Replaced with an
    instance-shaped contract (`"score": integer (1..10)`): **first-pass 0.73 → 1.00**, with fewer
    tokens than the schema used.
  - Three of my assertions were wrong rather than the agent: keyword lists rejected real stakes
    ("thought-leadership brand", "coverage priorities"), so they were replaced by an echo detector
    and the judge; `expect_low_confidence` was wrong for a clearly-irrelevant event (being sure
    something does not matter is still being sure), so the eval asserts the admission in the reason
    instead; and one band was over-precise.
- 2.4 Middleware around a model call (`app/agents/middleware.py` + `LLMPipeline`). The router already
  owns retries, tracing and the budget, so middleware covers what it must not guess at — shaping the
  request before it leaves the process:
  - `scrub_secrets` strips credentials **first**, because a leaked key otherwise lands in the
    response cache and the trace backend as well, where it lives indefinitely. Emails are opt-in:
    a simulated persona's address is legitimate content, and redacting it would corrupt the world.
  - `trim_to_context` finally *uses* the `context_tokens` the registry has declared since 1.1 —
    nothing checked whether a prompt fit. Drops oldest turns, never the system message or the newest
    turn, and truncates mid-message only when one message alone overflows.
  - `guard_request` refuses what still cannot fit, with our error rather than a provider 413 fifteen
    seconds later.
  - `record_shaping` reports redactions and trims on the response and span.
  - **Order is semantic, and tested**: `trim` before `guard` makes a long request succeed, while the
    reverse rejects the very request trimming would have fixed. `record_shaping` is the documented
    counter-example — it works on the way out, so its position changes nothing, and a test says so
    to stop someone "fixing" it.
  - `run_structured` takes any caller with `complete`, so agents get middleware for free.
  - **Wired as the default path, not an opt-in.** The application publishes `app.state.llm`
    (`LLMDep`) as an `LLMPipeline` and deliberately no longer publishes a bare `ModelRouter`: an
    unprotected handle on `app.state` is one someone eventually reaches for, and then an unscrubbed,
    unbounded prompt goes out. `/readyz` and the cost endpoint reach breakers, ledger and budget via
    `pipeline.router`; a test asserts no bare router is reachable. Startup logs the active chain.
  - To be explicit about layers: this is SimuFish's own per-call middleware, **not** LangChain
    `create_agent` middleware. The latter wraps the agent *loop* (tool-or-answer, state
    summarisation) and arrives in Phase 3; the two will coexist, with this one underneath.
- 2.4 fixes found by running it against live providers:
  - **Groq's free-tier TPM is 8,000, not the 200,000 declared.** Groq reports it in
    `x-ratelimit-limit-tokens`, and an oversized prompt gets a 413 quoting the limit. The buckets
    enforce exactly what the registry says and do not adapt at runtime, so a too-generous number is a
    real bug — a comment claiming they self-tighten was also wrong and is gone.
  - A 413 now classifies as `request_too_large` instead of a generic `llm_error`: waiting cannot
    help, but a model with a bigger window might, so the router fails over. Verified live —
    `route=[('openai/gpt-oss-20b','request_too_large'), ('gemini-3.5-flash-lite','ok')]`.
- 2.3 Tools, with four guarantees so an agent loop never has to defend itself (`app/agents/tools/`):
  - **Typed arguments.** Pydantic validates before the handler runs, and a bad argument returns as a
    *retryable* envelope the model can correct — it never spends the turn's budget.
  - **Nothing raises.** Every failure becomes `ToolResult.failed(...)`. Handlers raise `ToolFailure`
    to name an expected failure (`not_found`, non-retryable, "use search_scenarios to find the right
    id"); anything unexpected becomes a generic retryable `tool_error`. That distinction is the
    point: a missing id and a dead database should not look the same to a model.
  - **Exactly-once writes.** A mutating tool's write and its idempotency record commit in **one
    transaction**, so there is no window where the write landed but was not recorded: a crash
    rolls back both, and a retry is free to succeed. Two concurrent duplicates race on the unique
    key; the loser's transaction — *including its write* — is rolled back and it returns the
    winner's recorded result. Scoped to the round, so acting again next round is still legitimate;
    read-only tools are never replayed, because the world changes between calls.
    A mutating tool registered without a database is **refused at construction** rather than given
    a weaker guarantee than its name implies. The limit, stated plainly: this covers mutations in
    our own database, which is what every planned mutating tool does; a tool with an external side
    effect would need reserve-then-execute with a lease.
  - **A per-turn budget.** Once spent, calls return `budget_exhausted` ("answer with what you
    already have") rather than failing the turn. Replays don't consume it.
  - Two real tools over real rows: `get_scenario` (seed documents opt-in, since they are long) and
    `search_scenarios` (previews, not whole prompts). Descriptions and field docs are written for the
    model — they are all it has when choosing a tool.
  - `tool_calls` (migrations 0008, 0009) is both the idempotency record and an audit trail, storing
    the **whole envelope** (`message` and `retryable` as well as `error_code`) so a replay reproduces
    the original result rather than a lossy approximation. Payloads are stored only for mutating
    calls, which is what a replay needs. `CallContext` gained `round`, which the key needs.
- 2.2 Structured output with three validation gates (`app/agents/structured.py`):
  1. **Schema** — parse into a Pydantic model; on failure the model is shown its own output plus the
     exact validation errors and asked to fix them (bounded repairs, default 2).
  2. **Semantic** — checks a schema cannot express, because they change per turn: `in_choices`
     (is this action in the agent's *current* legal set) and `ids_exist` (the anti-fabrication
     check). These go through the same repair loop, since the model can fix them.
  3. **Degraded fallback** — a caller-supplied safe value (`wait`, importance 5) so one bad
     generation cannot halt a 20-round run. With no fallback, exhaustion raises.
  - `extract_json` recovers the object from code fences, leading prose and braces inside strings —
     refusing those would waste a repair round on a reply that was actually correct.
  - **`structured_first_pass_rate` is derivable from the ledger** (migration 0007) from attempt
     numbers alone: a second attempt exists only because the first failed a gate, so counting
     attempt-2 rows counts failed first attempts without storing a verdict per row. Exposed on
     `GET /runs/{id}/cost` alongside `structured_calls`.
  - Repair and JSON instructions are **templates**, not inline strings (`system.repair`,
     `system.json_only`): every instruction we send a model lives in a file. `system.*` joins
     `smoke.*` as utility prompts — they have no role, task or abstention rule to declare.
  - Deliberately *not* using provider-native structured output (`with_structured_output` /
     `response_format`): prompt-and-parse keeps one router path for every provider, so caching,
     the ledger, breakers and Ollama all behave identically. Phase 2.5's eval harness will measure
     the first-pass rate and tell us whether native enforcement is worth a second path.
  - Verified live: gate 1 passed, gate 2 rejected `action='trial'` as illegal for that turn, and the
     repair returned a legal action with real memory citations — ledger showing
     `structured_calls=1, repaired=1`.
- 2.1 Prompt discipline. The registry (files, renderer, variable checks, content-hash versions)
  landed with 1.5; this adds the **contract** and closes the accounting loop:
  - Every agent prompt must declare `## Role`, `## Task`, `## Inputs`, `## Output`, `## Constraints`
    and `## When you do not know`, **each with a body**, and the `Inputs` section must explain every
    declared `{variable}` — matched on whole words, so `feed` is not considered documented because
    the section mentions `feedback`. All failures are reported in one pass.
    `PromptRegistry.validate_all()` enforces it and a unit test runs it over every shipped template,
    so a non-compliant prompt cannot land. Prompts named `smoke.*` are utility plumbing and exempt;
    nothing else is.
  - The abstention section is a correctness requirement, not documentation: the PRD targets ≥90%
    abstention on unanswerable questions, and an agent cannot refuse if its prompt never said how.
  - `prompt_version` is now recorded on **every** token-ledger row — live calls, replays and
    terminal failures — with a `tokens_by_prompt_version` breakdown on `GET /runs/{id}/cost`
    (migration 0006). A cost or quality regression is therefore traceable to one prompt edit.
    The field has no default, so a template-less call (legitimate: an agent may build messages from
    a schema) has to say so explicitly, and the router logs `llm.unattributed_call` when it happens —
    representable, but never silent. Their tokens are reported as
    `unattributed_tokens`, so `tokens_by_prompt_version` plus that figure accounts for every token
    in a run — a breakdown whose parts do not sum to the total cannot be trusted.
  - `app/agents/prompts/README.md` documents the contract and the conventions (retrieved context
    goes in a variable, never inline, so the version hash tracks instructions and not data).

### Phase 1 — LLM plumbing
- 1.5 Observability and the prompt registry: OpenTelemetry spans around every routed call
  (`simufish.llm.<task>` with a child `simufish.llm.attempt` per provider call), carrying OTel GenAI
  attributes (`gen_ai.system/request.model/usage.*`) plus `simufish.{task,run_id,agent_id,
  prompt_version,cache_hit,attempts,failed_over,route,cost_usd}`. Exported over OTLP to a
  self-hosted Langfuse (`make obs-up`, kept in a separate compose file so the dev stack stays small);
  LangSmith is a separate env-flagged opt-in, sampled at 10% to respect its 5k traces/month.
  - Instrumented code is unconditional: with no provider installed, OpenTelemetry's no-op tracer
    means zero cost and no `if tracing_enabled` branches in the router.
  - Prompt registry: templates are Markdown files whose **content hash is the version**, attached to
    each request — so it reaches both the trace and the response cache key, and editing a prompt
    invalidates its recordings automatically.
  - Verified in a real self-hosted Langfuse (v4): both spans land, nested, with usage parsed into
    Langfuse's native `usage_details` and every `simufish.*` attribute present.
  - `make obs-up` hardening after first contact: Langfuse's compose publishes Postgres on 5432,
    Redis on 6379, ClickHouse on 8123/9000 and MinIO on 9090/9091, which collide with whatever is
    already running locally — only the web UI is published now (on 3001), the rest reach each other
    over the compose network. It also runs under its own compose project (`simufish-obs`), because
    sharing ours meant `make down` and `make obs-down` could remove each other's networks. The
    instance is seeded with the API keys from `.env`, so tracing works on first boot.
    Added `make obs-logs` and `make obs-reset`.
- 1.4 Cost accounting and budget guardrails: every call writes one `token_ledger` row (run, agent,
  task, model, outcome, tokens, latency, cache hit, attempts, notional cost) — including failures
  and replays, so "where did the tokens go?" is answerable from data. A per-run token ceiling is
  checked *before* a provider is reached and raises `BudgetExhaustedError`, which never retries and
  never fails over (the budget is per run, not per provider). `GET /api/v1/runs/{id}/cost` returns
  the rollup with a by-model and by-task breakdown.
  - Attribution uses a context variable (`call_context(run_id, agent_id)`), so the Phase 10 loop
    sets it once per turn instead of threading ids through every call site; concurrent agent turns
    cannot see each other's context.
  - Replays are recorded but non-billable: they neither spend budget nor are blocked by one, so a
    run that is out of budget stays reproducible.
  - `LedgerEntry`/`CostRollup` moved to `app/domain/cost.py` — import-linter caught infrastructure
    importing the LLM layer for them, and a value object both layers need belongs in the domain.
  - An empty completion caused by output-budget starvation is now non-retryable: a reasoning model
    starved at the same ceiling fails identically, so retrying it wasted three attempts and tripped
    the circuit breaker (observed live with gpt-oss-20b at a 256-token cap).
- 1.3 Response cache and deterministic replay (`llm_cache`): key = SHA-256 of prompt, model,
  sampling and `prompt_version`, so editing a prompt invalidates its recordings and a parameter the
  model ignores does not fragment the cache. Three modes — `live` (call and record), `cache_first`
  (replay when recorded), `replay_only` (serve only recordings; a miss raises `CacheMissError`
  naming the fix). Tests and CI run in `replay_only`, so they cost zero tokens and replay identical
  bytes. `make record t=<path>` re-records intentionally.
  - The cache sits **above** admission control and breakers: a replay costs the provider nothing, so
    it must not spend a free-tier quota. Verified: 50 replays leave the daily counter untouched.
  - Checked per candidate, so a run that failed over still replays from the model that served it.
- 1.2 Rate limiting, retries, breakers and failover, behind one `ModelRouter.complete(task, request)`:
  priority admission control (RPM/TPM token buckets per model plus a **Postgres-persisted** RPD
  counter that a restart cannot reset, resetting on each model's own timezone boundary),
  full-jitter exponential backoff that honours a provider's `retry_after`, two-tier circuit breakers
  (model and provider, with half-open probes and doubling cooldowns), and provider failover. The
  route taken is recorded on every response and on `AllCandidatesFailedError`.
  - When capacity is short, waiters are served by priority, not arrival: a persona turn that blocks
    the simulation loop outranks a reflection, which outranks a report.
  - Breakers count calls, not candidates, so three failed attempts are three pieces of evidence.
  - `make llm-smoke` now also makes one routed call and prints the route.
- 1.1 Provider adapters and model registry: one `ChatProvider` contract over Gemini, Groq and
  Ollama (a single LangChain-backed adapter plus a per-provider builder, `max_retries=0` because
  the router owns retries); a registry declaring capabilities, free-tier limits and list prices;
  a task -> model policy map; and `SIMUFISH_LLM_PROVIDER_OVERRIDE` to move the whole app onto one
  provider. Every provider exception is classified once into a retry-aware error hierarchy.
  Verified against live providers with `make llm-smoke`.
  - Readiness is a deployment signal: missing provider credentials make `/readyz` 503 and name the
    unroutable tasks. The integration fixtures are hermetic (explicit settings, no ambient `.env`),
    so the suite behaves identically with and without real keys.
  - A blank env value (`SIMUFISH_LLM_PROVIDER_OVERRIDE=`) now means "unset" instead of failing
    settings validation at startup.
  - Registry corrections found by calling the real API: `gemini-2.5-flash*` is retired for new
    keys, the 3.x models are served on the **v1** path (v1beta 404s), and `gemini-3.5-flash-lite`
    uses **fixed sampling** (temperature ignored) — now declared as `supports_temperature=False`.
    Current models: `gemini-3.8-flash` (~20 RPD free) and `gemini-3.5-flash-lite` (~500 RPD).

### Phase 0 — Foundations & skeleton
- 0.1 Tooling: `uv` project (Python 3.12), ruff, mypy (strict on `app/domain` + `app/memory`),
  pytest, pre-commit, `Makefile`, documented `.env.example`, Postgres 16 + pgvector via docker compose.
- 0.2 FastAPI skeleton: layered package per PRD 12.1, app factory + lifespan (DB pool, model
  registry warm-up), typed settings, structlog JSON logging with request ids, one error envelope,
  `/healthz` + `/readyz`, layering enforced by import-linter and a unit test.
- 0.3 Persistence: async SQLAlchemy 2.0 engine, repository pattern, Alembic (pgvector extension +
  `scenarios`), Scenario CRUD as the reference vertical slice, integration tests on a throwaway DB.
- 0.4 Frontend skeleton in `platform/`: Next.js 16 App Router, Tailwind 4, shadcn/ui, TanStack Query,
  API types generated from OpenAPI (`make types`), scenario list/create screen, backend status badges.
- 0.5 CI: GitHub Actions — lint, mypy, import contracts, migration up/down/up, tests with Postgres.
  Backend only; the frontend should checked locally (`npm run typecheck && npm run build`).
