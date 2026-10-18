# The model router: rate limits, reliability, replay, cost, traces
**Phase:** 1 · **Date:** 2026-10-17

## What problem does this solve?
Free tiers are the binding constraint of this project: the best model we can reach allows about
**20 requests a day**. Everything above the LLM layer — 16 agents taking turns for 20 rounds — would
be unbuildable if each caller had to think about quotas, retries, outages and cost. The router makes
one promise instead: *give me a task and a request; you get an answer or a typed error, and the
accounting is already done.*

## How it works
`ModelRouter.complete(task, request)` runs seven gates, in this order:

```
candidates → cache → budget → breakers → admission → retries → failover
```

Order is the design. The **cache is above everything**, because a replay costs the provider nothing —
it must not spend a quota or count as evidence that a model is broken. The **budget is above the
breakers**, because a run that is out of tokens should not even look for a provider. **Admission is
below the breakers**, because waiting in a queue for a model that is already failing is wasted time.

Three things are declared once, in the registry, and consumed everywhere: capabilities
(tools, structured output, seed, *temperature*), free-tier limits (RPM/TPM/RPD and the timezone the
day rolls over in), and list prices. No model string or provider name appears anywhere else.

## The code that matters
Reconciling a request against what a model can actually do — one function that prevents three
separate classes of bug (ignored parameters, provider 400s, and a fragmented cache):

```python
def for_spec(self, spec: ModelSpec) -> Sampling:
    tokens = self.max_output_tokens
    if tokens is not None and spec.max_output_tokens is not None:
        tokens = min(tokens, spec.max_output_tokens)  # never ask for more than it can give
    return Sampling(
        self.temperature
        if spec.supports_temperature
        else DEFAULT_TEMPERATURE,  # fixed-sampling models
        tokens,
        self.seed if spec.supports_seed else None,
    )
```

It is used for building the client, for the client cache key, **and** for the response cache key — so
two temperatures that a fixed-sampling model ignores hit one cached entry instead of two.

## Numbers
- **218 tests**, all offline. The monotonic clock, the wall clock and the sleeper are injected, so
  "100 concurrent calls are paced by a 30 rpm limit" is asserted in milliseconds.
- Live: Groq ~0.7 s, Gemini Flash-Lite ~1–4 s, **replay 0 ms**. Notional cost per smoke call
  $0.00002–$0.00008; actual spend $0 (free tiers).
- Free-tier reality that reshaped the task policy: `gemini-3.8-flash` ≈ **20 RPD**,
  `gemini-3.5-flash-lite` 500 RPD, Groq `gpt-oss-20b` 1 000 RPD / 30 RPM.
- One routed call produces a 1 212-byte OTLP payload; in Langfuse it arrives as two nested spans
  with usage parsed into `usage_details {input, output, total}`.

## Answers to the Phase 1.0 questions
- **Why a bucket per dimension?** RPM, TPM and RPD fail differently. A single semaphore can satisfy
  requests-per-minute while blowing tokens-per-minute on one long prompt, and neither notices that
  the day's allowance is gone. RPD also outlives the process, so it is the one that must be persisted.
- **What does jitter prevent?** Six persona turns fan out, all hit the same 429, and all retry at
  `base·2ⁿ` — in lockstep, producing another synchronised 429. Full jitter (`uniform(0, window)`)
  spreads them, which matters more at our concurrency than the extra wait costs.
- **Why key the cache on `(prompt, model, params, seed, prompt_version)`?** Anything that can change
  the answer must change the key, or a replay is a lie. `prompt_version` is the subtle one: editing a
  template with no code change would otherwise keep replaying answers to the old wording.

## What I got wrong first
1. **Retired models.** `gemini-2.5-flash` 404s for new keys, and the 3.x models are only served on
   the `v1` path. No amount of local testing finds this — only a live call does.
2. **Breakers counted candidates, not calls.** Three failed attempts registered as one failure, so
   the circuit never opened. Two tests caught it.
3. **A layering violation I introduced myself.** `infra` imported `app.llm` for the ledger entry
   type; import-linter failed the build. A value object both layers need belongs in `domain`.
4. **Retrying the un-retryable.** A reasoning model starved of output budget returns empty text
   *deterministically* — we burned four attempts on it and tripped the breaker before failing over.
   Now that specific case is non-retryable.
5. **Per-test tracer providers.** OpenTelemetry's proxy tracer caches the first real provider, so
   swapping providers between tests silently sent spans to the first exporter.
6. **Credentials decided which recordings were visible.** The failover chain was filtered by which
   providers had keys — sensible for a live call, wrong for a replay, which contacts nobody. One
   fixture had been recorded under a fallback model (the preferred one was rate-limited at record
   time), and CI, which has no keys, pruned that provider from the chain and could not find its own
   recording. Credential checks now happen *after* the cache lookup. The general lesson: a gate
   placed before the cache silently changes what the cache can serve.
7. **Borrowing someone else's compose file.** Langfuse publishes six host ports and assumes it owns
   them; it collided with a local Postgres on 5432, and because it ran under our compose project,
   tearing it down removed our dev network too. Fixed by publishing only the UI port and giving it
   its own project name — the lesson being that an upstream compose file is a dependency, not a
   drop-in.

## What I'd do differently at 10× scale
- Move admission control out of the process. In-memory buckets are per-replica; two API replicas
  would each think they own the full RPM. Redis token buckets (or a sidecar proxy) are the next step.
- Make the cache content-addressed on disk, not in Postgres: at a million recorded responses the
  table becomes the biggest thing in the database for no relational benefit.
- Sample traces by task rather than globally — persona turns are high volume and low information;
  world-building and reports are the opposite.
