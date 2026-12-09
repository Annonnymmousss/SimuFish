# Frontend assembly

Phase 13 has no learning corner, by design. The goal was a clickable demo built
from blocks, under a hard cap of 5–6 sessions. This note lists what was
assembled, what was cut, and what the browser caught that the tests did not.

## Sessions

| Subphase | Session | What landed |
|---|---|---|
| 13.0 | user | Setup, marked complete by the user; its gaps were closed in 13.1 |
| 13.1 | 1 | Sidebar shell, scenarios list and form, world review tables, React Flow graph |
| 13.2 | 2 | Run launcher, live run viewer (one `EventSource`), virtualized feed, charts, controls, cost badge |
| 13.3 | 3 | Agent drawer, decision inspector, retrieval-weight sliders |
| 13.4 | 4 | Compare page, report page, agent interview |

Four sessions against a cap of 5–6.

## What was assembled, and from what

| Need | Block or library | Custom code that remains |
|---|---|---|
| Shell and nav | shadcn `sidebar` | Route ownership for the active item |
| Tables (world, memories, beliefs) | shadcn `table` + TanStack Table v8 | Column definitions |
| World graph | React Flow + dagre | Node/edge mapping |
| Run feed (300+ rows) | react-virtuoso `GroupedVirtuoso` | Row renderers |
| Charts (metrics, timeline, deltas) | recharts via shadcn `chart` | Data shaping |
| Drawers, tabs, sliders, badges, alerts | shadcn (Base UI) | None |
| Report | react-markdown over the server's own Markdown | A components map (links, kind badges) |
| Agent chat | assistant-ui `useLocalRuntime` | A one-call adapter and a citation renderer |
| API types | `openapi-typescript` from the app factory | None; `make types-check` guards drift |

The codebase has no hand-drawn charts, no windowing and no chat state machine.

## Backend changes the frontend needed

The phase is called assembly, but three screens needed data or actions the
backend did not offer yet:

- **13.3: the retrieved set.** A deliberation stored only the memories the model
  cited. To show what it was offered and passed over, each `AgentDeliberation`
  now records every retrieved memory with its score components and whether it
  was citable.
- **13.3: inspection routes.** An agent snapshot, paged memories, and a
  retrieval preview. The preview runs the agents' own `recall()` path and
  records no access.
- **13.4: `POST /runs/repeats/{group_id}/pair`.** Pairing requires the new
  group's captured config to differ from the control's in exactly the declared
  JSON Pointer paths. A browser cannot build that body reliably. The server now
  clones the control and changes only the questions asked, so the request
  itself is the declaration.

## What was cut

- **Lighthouse.** Not run; no Lighthouse install on this machine (`[~]`, command
  in the roadmap).
- **Intervention types.** The compare launcher offers one kind: a question to one
  agent. Persona controls, action risks and setup changes are still API-only.
- **Finding a run's repeat group.** No endpoint maps a run to its repeat group.
  Compare links appear when a run was opened from a launch (`?group=`); otherwise
  paste the group ID.
- **Run index.** `/runs` takes a pasted ID; there is no list of runs.
- **Report generation progress.** One blocking button. Generation takes under a
  minute with live models; there is no streaming progress.
- **World graph editing.** Read-only, as planned ("read-only first").
- **Live-only states seen only by mechanism:** the inherited-memory banner
  (13.2) and "readable once round N resolves" in the decision drawer (13.3).

## What was got wrong first

Most of these were found only in the browser:

- The agent route reported degraded retrieval while hybrid retrieval ran. It
  never received the embedder.
- Drawers opened scrolled past their content: Base UI focused the first button.
- The divergence callout said every delta stayed in the band when one round had
  left it. Not a divergence by the two-round rule, but the sentence was false.
- Listing every metric in the delta chart (52 of them) hid the four that moved.
- npm installed TanStack Table v9 by default. Its API is not the one shadcn's
  data-table pattern is written for, so it is pinned to v8.

Stub providers made all of this checkable without quota. Each stub reads its
own prompt: the persona cites its first credible tag, the Analyst queries then
claims, the critic grades, the interview cites its top memory. The verification
ran through the real retrieval, verification and storage paths.
