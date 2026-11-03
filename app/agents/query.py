"""HyDE: search for something shaped like an answer, not like a question.

A dense retriever matches a query's embedding against memories' embeddings, and
those two kinds of text are not alike. "What is Beta Payroll charging per seat?"
is an interrogative with no price in it; the memory that answers it is a
declarative with a number. Hypothetical Document Embeddings closes that gap by
asking a model to write the memory it hopes to find and embedding *that*.

It lives here rather than in `app/memory/` for the layering reason that keeps the
memory layer portable: this needs the LLM pipeline, and `app/memory/` may not
import it. The deterministic strategies that need no model stay in
`app/memory/query.py`.

The costs are worth stating plainly, because they decide whether this is worth
using at all:

* **One model call per retrieval.** Retrieval happens once per agent per round,
  so sixteen agents over twenty rounds is 320 calls — more than the simulation's
  own reasoning in some configurations, and squarely into free-tier territory.
* **The hypothetical is wrong on purpose.** It invents a price, a date, a name.
  That is fine for a search probe and would be a disaster if it ever reached a
  prompt, so it is never stored and never shown.
* **It cannot be deterministic the way the other strategies are.** Temperature is
  zero and the call is cached by content, but a model change changes every query.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from app.core.logging import get_logger
from app.llm.errors import LLMError
from app.memory.query import (
    BuiltQuery,
    QueryInputs,
    keyword_expression,
    salient_terms,
)

_log = get_logger("app.agents.query")


class Hypothetical(BaseModel):
    """The invented memory. Short, because an embedding of a paragraph is mush."""

    hypothetical: str = Field(min_length=10, max_length=300)


def _is_a_memory_not_a_question(value: Hypothetical) -> list[str]:
    """Gate 2: a hypothetical phrased as a question is the problem, restated.

    The whole point is to produce text shaped like a stored observation. A model
    that returns "What is Beta Payroll charging?" has given back the query, and
    embedding it would reproduce exactly the mismatch HyDE exists to remove.
    """
    text = value.hypothetical.strip()
    if text.endswith("?"):
        return ["the hypothetical is a question; write the answer as a statement instead"]
    opener = text.split(" ", 1)[0].casefold()
    if opener in {"what", "which", "who", "when", "where", "why", "how", "is", "does", "do"}:
        return [
            f"the hypothetical starts with '{opener}', which reads as a question; "
            "write it as a memory stating a fact"
        ]
    return []


class HydeStrategy:
    """Build the dense query from a model-written hypothetical answer.

    The keyword half still comes from the *question*, not from the hypothetical.
    That is deliberate: the hypothetical's specifics are invented, so searching
    for its made-up invoice number would match nothing at best and the wrong
    memory at worst. The question's salient terms are real.

    Falls back to the question when the model cannot be reached, which makes this
    strictly a dense-query improvement attempt rather than a dependency.
    """

    name = "hyde"

    def __init__(
        self,
        caller: StructuredCaller | LLMPipeline,
        *,
        prompts: PromptRegistry | None = None,
        keep_question: bool = True,
    ) -> None:
        self._caller = caller
        self._prompts = prompts or PromptRegistry()
        #: Whether to retrieve for the question *as well as* the hypothetical and
        #: fuse the two. On by default: a hypothetical that wanders off topic
        #: would otherwise replace a perfectly good query.
        self._keep_question = keep_question

    async def build(self, inputs: QueryInputs) -> BuiltQuery:
        question = inputs.question.strip()
        terms = salient_terms(question, inputs.entities)
        keywords = keyword_expression(terms)
        try:
            result = await run_structured(
                self._caller,
                task="reconcile",
                prompt=self._prompts.render(
                    "memory.hyde",
                    question=question,
                    entities=", ".join(inputs.entities) or "(none known)",
                ),
                output=Hypothetical,
                checks=[_is_a_memory_not_a_question],
                fallback=lambda: Hypothetical(hypothetical=question),
                temperature=0.0,
                max_output_tokens=400,
                prompts=self._prompts,
            )
        except LLMError as exc:
            _log.warning("hyde.unavailable", error=f"{type(exc).__name__}: {exc.code}")
            return BuiltQuery(dense=question, keywords=keywords, strategy=f"{self.name}-degraded")

        hypothetical = result.value.hypothetical.strip()
        extra: Sequence[str] = (question,) if self._keep_question else ()
        return BuiltQuery(
            dense=hypothetical,
            keywords=keywords,
            extra=tuple(extra),
            # The real question, so the cross-encoder is never shown the
            # invented one: measured, that cost 0.19 nDCG.
            question=question,
            strategy=self.name,
            notes={"hypothetical": hypothetical, "source": result.source},
        )
