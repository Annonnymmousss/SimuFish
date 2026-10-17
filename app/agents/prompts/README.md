# Prompts

One Markdown file per prompt, named `<area>.<prompt>.md`. The **content hash is the
version** — there is no `v1`/`v2` in the filename to remember to bump. That version
travels with every request into the response cache key, the token-ledger row and the
trace, so editing a prompt invalidates its recordings and is visible in cost reports.

```python
rendered = PromptRegistry().render("persona.turn", name="Priya", feed=...)
ChatRequest(messages=..., prompt_version=rendered.version)  # persona.turn@7a2f87f7671b
```

Variables are `{snake_case}`; `{{braces}}` are literal (useful for JSON examples).
A missing or unexpected variable raises at render time rather than reaching a model.

## The contract

Every **agent** prompt has these `##` sections. `PromptRegistry.validate_all()`
enforces it and a unit test runs it over every shipped template.

| Section | Why it exists |
|---|---|
| `## Role` | Who the model is. Personas get their identity and stake here. |
| `## Task` | The single thing to produce this turn — not a list of hopes. |
| `## Inputs` | What each `{variable}` means. The placeholders tell the *code* what to substitute; this tells the *model* what it is looking at ("memories: retrieved observations whose ids you must cite"). Every declared variable must appear here. |
| `## Output` | The exact shape. Phase 2.2 binds a Pydantic schema; the prompt still states it, because a model that is told the shape produces valid output far more often. |
| `## Constraints` | Hard limits: what it may not do, which inputs it may use, length. |
| `## When you do not know` | The abstention rule. The PRD targets ≥90% abstention on unanswerable questions, and an agent cannot refuse if its prompt never told it how. This is the section most easily forgotten and the one that most changes behaviour. |

Three things are checked, and all failures are reported at once:

1. **Every section is present.**
2. **Every section has a body.** A heading on its own satisfies nothing.
3. **Every `{variable}` is explained under `## Inputs`**, matched on whole words — a
   substring test would accept `feed` as documented because the section mentions `feedback`.

Prompts named `smoke.*` are **utility** prompts — plumbing with no agent behind them —
and are exempt. Nothing else is.

## Conventions

- Keep the role short and concrete; it is prepended to every call and costs tokens each time.
- Put retrieved context in a `{...}` variable, never inline in the template, so the
  version hash tracks the *instructions* and not the data.
- State negative constraints positively where possible ("cite memory ids you were given"
  beats "do not invent memory ids") — then add the negative as a backstop.
