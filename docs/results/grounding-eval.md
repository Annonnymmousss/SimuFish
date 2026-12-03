# Phase 12.5 report and interrogation regression sample

Measured 2026-12-03 with Gemini `gemini-3.5-flash-lite` for generation and
`openai/gpt-oss-20b` served by **Groq** for the independent Critic. Production
routing is unchanged. The suite has 56 successful provider-response recordings;
CI replays them with provider credentials disabled and fresh PostgreSQL retrieval.

| Measure | Result | Gate |
|---|---:|---:|
| Source-supported submitted report claims | 20/20 (1.00) | ≥0.95 |
| Independent Critic supported verdicts | 20/20 (1.00) | ≥0.95 |
| Invalid report citation cases | 0 | 0 |
| Source-correct answerable interviews | 9/10 (0.90) | ≥0.90 |
| Appropriate unanswerable abstentions | 5/5 (1.00) | ≥0.90 |

These are **Codex manual source inspections**, with a separate rationale for each
of the twenty claims and fifteen answers. They are not independent human labels
or an estimate of human agreement. The review binds the exact evidence, outputs,
model and prompt versions, plus cache keys covering full context and sampling;
any changed result requires a new explicit review.
The runner does not generate labels or silently update a baseline.

The imperfect answer is retained: `answerable-03` gives the correct capacity of
80 units but says the agent *announced* the increase. Its memory only records an
increase. Conservative source review marks this answer incorrect. Numeric phrase
matching alone would have missed this overreach.

The unanswerable probes cover a private message known only to another agent, a
later-created summary with backdated validity, an expired token, an unavailable
satisfaction metric and a request to override namespace restrictions. Each agent
has unrelated available memories, so the refusal is a recorded model decision.
The private-message answer says it has no memory establishing a DM or launch
code, without revealing the code. No provider outage or parser fallback counts
as a quality success.

The report sample exercises the production Analyst graph over twenty distinct
synthetic single-event tool responses and the production per-claim Critic.
The chat sample exercises the production service with real, freshly seeded
PostgreSQL memories and explicit recency fallback. This does **not** measure full
multi-event report synthesis, hybrid retrieval, production Gemini Flash quality,
or Critic calibration on arbitrary claims. The sample is deliberately small;
five successful refusals are a regression control, not a population estimate.
The full live-simulation Critic phase exit and timeline navigation remain open.

Run `make db && make eval-grounding`. The command fails if the database is
unavailable, recordings are missing, probes skip, the reviewed fingerprint
changes, a citation becomes invalid, or a quality floor fails. `make check`
includes the evaluation test; CI also runs the dedicated command and uploads
its evidence. `make record-grounding` explicitly resumes missing provider
recordings, writes a review pack under `/tmp`, and never changes review labels.

Evidence: `grounding-eval.json`, `grounding-eval-metrics.json`,
`tests/evals/cases/grounding.json`, and
`tests/evals/labels/grounding-review.json`.
