# Security

SimuFish is a research tool, not a multi-tenant service. Its security model is
sized to one realistic threat: **a public demo URL whose model quota, database
and logs belong to whoever deployed it.** This page says what is protected, how,
and what is not.

## What is protected, and how

| Concern | Control | Where |
| --- | --- | --- |
| Strangers spending model quota | Every non-GET request under `/api/v1` needs `X-API-Key`; reads stay open | `app/api/security.py` |
| A production API that is accidentally open | `SIMUFISH_APP_ENV=prod` refuses to start without a key of 24+ characters, or with `*` in the CORS list | `Settings._production_is_locked` |
| Cross-origin writes from other sites | CORS allowlist from config, explicit methods and headers, no credentials | `app/main.py` |
| Memory exhaustion by large bodies | 1 MiB cap on request bodies (64 MiB for bundle import), enforced from `Content-Length` *and* while streaming chunked bodies | `app/api/limits.py` |
| Oversized scenarios | At most 5 seed documents of 20,000 characters, an 8,000-character prompt | `app/domain/scenario.py` |
| Tampered run bundles | Tables, columns, run ownership, checkpoint thread and status validated before one all-or-nothing transaction | `app/services/bundles.py` |
| Secrets in logs | One redaction processor over every log line (keys, tokens, DSN passwords, credential-named fields) | `app/core/redaction.py` |
| Secrets in prompts | `scrub_secrets` middleware on every model call | `app/agents/middleware.py` |
| Vulnerable dependencies | Lockfiles enforced in both images (`uv sync --locked`, `npm ci`); `make deps-audit` | `Makefile` |

### Why the key is checked by method, in middleware

The line is drawn by HTTP method rather than by route, so a write endpoint added
later is protected the day it is added; nobody has to remember to opt it in.

The cost is that two reads shaped as POSTs need the key too: the retrieval
preview in the agent inspector (it embeds and reranks a query, which can spend
provider quota) and the declared-paths config comparison on a run's config
page. The GET config diff beside it stays open. On a locked deployment an
anonymous viewer sees "needs the write key" in those two panels and nowhere
else.

It is enforced in ASGI middleware, before routing. The first version was a
router-level FastAPI dependency, and its own tests caught the problem: FastAPI
resolved the route's database-session dependency *before* the key check, so an
anonymous POST to a database-less app returned 503 instead of 401. In
production that means opening a database session for a caller who is about to
be refused. Middleware runs before any dependency and before the body is read.
The key is compared in constant time (`hmac.compare_digest`).

### Why the frontend does not hold the key

Anything in a Next.js client bundle (`NEXT_PUBLIC_*`) is public, so a key built
into the frontend would protect nothing. Instead the person who may spend the
quota pastes the key once ("Set write key" in the sidebar); it stays in that
browser's `localStorage` and is attached to writes only. Anyone else can browse
every world, run and report, and gets a clear "needs the write key" message if
they try to build or run. If the browser blocks storage, the app behaves as if
no key were set.

## Prompt injection: seed documents are untrusted input

A scenario's seed documents are pasted by a user and read by a model. Assume they
contain instructions aimed at that model ("ignore your instructions and…"). The
design does not rely on the model resisting them. It relies on what the model's
output is *allowed to do*:

1. **Extraction output is schema-constrained.** Every world-build step goes
   through `run_structured` with a Pydantic output type (entities, relations,
   rules). Text that does not parse into the schema is rejected and retried, not
   interpreted. An injected instruction can at most change the *values* in those
   fields.
2. **Every extracted fact must cite text that is actually in the sources.**
   `locate()` (`app/agents/chunking.py`) looks the quoted evidence span up in the
   documents: verbatim, then with whitespace collapsed, then case-insensitively.
   Anything it cannot find is reported as `uncited` and kept out of the world. An
   injection cannot add a fact the documents do not contain; it can only
   misdescribe text that is there.
3. **Nothing a model writes is executed.** There is no `eval`, `exec`,
   subprocess, `pickle` or YAML loading anywhere in `app/`. Rules are enforced
   in code only through explicit, typed `RuleBinding`s supplied at launch
   (`app/domain/rules.py`: "no prose interpretation"); a rule's prose statement
   is never turned into behaviour.
4. **A human approves every world before it is used.** The build stops at an
   approval interrupt; the reviewer sees each entity, relationship and rule with
   its cited span, and a world nobody approved cannot be run (`RefereeConfig`
   refuses an unapproved world).
5. **Quoted spans are escaped in the UI.** React escapes every string it
   renders. Reports are rendered by `react-markdown` without `rehype-raw`, so raw
   HTML in model output is shown as text, and its default URL transform drops
   `javascript:` links. The only `dangerouslySetInnerHTML` in the frontend is the
   chart component's CSS variables, built from static configuration in code,
   never from data.

The same reasoning covers agent turns during a run. Events and memories reach
persona prompts marked as "untrusted simulation data", proposals are validated
against the action contract and the referee's rules, and an action that fails
validation is recorded as a rejection, not executed.

### Known gap

The world-build prompts (`world.extract_entities`, `world.extract_relations`,
`world.derive_rules`) do not yet tell the model that source text is untrusted,
while the persona, analyst and critic prompts do. Adding that sentence changes
the prompts' content hashes, which invalidates the committed extraction-eval
fixtures that `make eval` replays in CI. It should land together with a
re-recording (`make record t=tests/evals/test_extraction.py`), which spends live
quota. The structural defences above do not depend on it.

## Not protected (by design, for now)

- **Per-user identity and rate limits.** There is one shared write key, not
  accounts. A leaked key can be rotated by changing `SIMUFISH_API_KEY`.
- **Read confidentiality.** Everything readable is meant to be shown. Do not
  put confidential material in seed documents on a public deployment.
- **TLS.** Terminated by the hosting platform, not by the app.

## Dependency audit

```bash
make deps-audit   # pip-audit over the locked Python set, then npm audit --omit=dev
```

The audit of 2026-12-10 found nothing in npm after fixes. Before them there were
13 advisories (1 critical, 5 high), every critical and high one reached through
the `shadcn` CLI, which was listed as a runtime dependency. It is a
build-time tool (`globals.css` imports its Tailwind preset; the production image
ships only Next's traced standalone output), so it moved to `devDependencies`.
Next.js moved from 16.4.2 to 16.5.1 for its own advisories, and `npm audit fix`
took care of the rest. The Python audit was not run in that session (see the
roadmap entry for 14.3).

## Reporting

Open a private security advisory on the repository rather than a public issue.
