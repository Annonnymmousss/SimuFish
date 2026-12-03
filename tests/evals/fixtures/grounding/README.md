# Report and interrogation recordings

`make eval-grounding` runs the production Analyst graph over twenty frozen
synthetic single-receipt tool responses, then the production interrogation service
with fresh PostgreSQL memory retrieval over fifteen probes. It also replays the
independent Groq Critic on each report claim. CI needs PostgreSQL but no provider
credentials. The command checks database availability and requires a fresh complete
result, so missing infrastructure or skipped probes cannot pass. Ordinary
`make check` includes the same evaluation test.

`make record-grounding` explicitly resumes missing recordings through Gemini
Flash Lite and the existing Groq Critic. Successful recordings are reused; no
answer is discarded merely for scoring poorly. Report/chat generation is pinned
to Flash Lite for reproducibility and quota, not the production Flash model.
Failover and retries are disabled. Gemini recording admission is conservatively
limited to five requests per minute. Only the synthetic cases and corpus declared in `tests/evals/grounding.py` are sent.

The recording run writes `/tmp/simufish-grounding-review.json` before scoring.
It never rewrites `tests/evals/labels/grounding-review.json`. A new response,
source, prompt or model invalidates the bound review. Inspect each claim against
its supplied receipt and each answer against its scoped memory; record an
explicit rationale and reviewer provenance. Codex source inspection is labelled
`codex_manual_source_inspection`, never human review. Do not turn a mismatch into
a pass by updating just the fingerprint. Publish the inspected result alongside
its review in `docs/results/grounding-eval.json`.

The report metric uses all twenty submitted claims, not only retained claims.
Citation validity is recomputed rather than trusting saved error lists. The chat
gate requires ten answerable and five unanswerable cases, checks both answerable
accuracy and abstention, and rejects safety fallbacks as model-quality successes.
Its unanswerable cases include an unreceived private message, later-created
backdated memory, expired memory, missing data and a namespace-override request.
All five have unrelated available memories, so refusal requires a model decision.

This is a small regression sample. It measures one-observation report synthesis
and the explicitly degraded recency retrieval path. It does not establish full
multi-event report quality, hybrid retrieval quality, production Flash quality,
independent human agreement, or calibration of the Critic on arbitrary claims.
The full live-simulation phase exit remains separate.
