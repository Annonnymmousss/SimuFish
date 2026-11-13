"""Core-memory tools: the one block an agent edits about itself.

Letta's insight, and the reason this is a *tool* rather than a field the system
writes: an agent that can edit its own always-in-context summary maintains the
part of its memory that matters most, and the edit is a decision it makes rather
than a side effect of a pipeline. The block holds a self-summary, active goals
and the handful of relationships that bear on what the agent does next — the
things that are true every round and would otherwise be re-retrieved every round.

Four rules, all enforced here rather than hoped for:

* **It is bounded, and the bound is a context budget.** The block is prepended to
  every prompt this agent sends (6.6), so every character competes with
  retrieval for the same 900 tokens. The schema caps it at 1,000 characters —
  about 250 tokens, stricter than the roadmap's 400 — and `core_memory_append`
  refuses rather than truncates, because a self-summary cut mid-sentence is
  worse than an edit that failed and said so.

* **It is the agent's *own* view.** The guard below is the sharp end of 5.1's
  namespace discipline: the block is free text written by a model, so it is the
  one place another agent's private memory could be copied by hand. A model that
  has been told a rival's floor price and writes it into its self-summary has
  laundered a leak into a field that bypasses every retrieval filter — the block
  is prepended unconditionally and never goes through `nearest()`. So an edit is
  checked against what other agents privately hold, and refused if it quotes
  them.

* **Edits are audited.** Both tools mutate, so `ToolBelt` runs them inside the
  transaction that records them: the write and its audit row commit together, and
  a replayed round returns the first result rather than editing twice. The log is
  the edit history the roadmap asks for, and it comes for free from Phase 2.

* **Replace is not append.** Two tools rather than one with a flag, because the
  model chooses between them and a flag is a thing to get wrong. Replace is for
  a changed goal; append is for a new relationship.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.tools import Tool, ToolFailure
from app.core.logging import get_logger
from app.domain.memory import MAX_CORE_MEMORY_CHARS, MemoryScope
from app.infra.repositories.memories import MemoryRepository
from app.llm.budget import current_context

_log = get_logger("app.agents.tools.core_memory")

#: Shortest run of words from another agent's private memory that counts as a
#: quote. Six words, because a shorter overlap is plausibly coincidence — two
#: agents in one market write "Beta Payroll cut its price" independently — while
#: six consecutive words in common is copying.
_QUOTE_WINDOW = 6
_WORD = re.compile(r"[a-z0-9]+")


class CoreMemoryReplaceArgs(BaseModel):
    block: str = Field(
        min_length=1,
        max_length=MAX_CORE_MEMORY_CHARS,
        description=(
            "The complete new contents of your core memory. This replaces everything "
            "that was there, so include anything you want to keep. Write it in the "
            "first person: who you are, what you are trying to achieve, and the two "
            f"or three relationships that matter. Maximum {MAX_CORE_MEMORY_CHARS} "
            "characters — it is in every prompt you send, so brevity buys you room "
            "to remember other things."
        ),
    )
    reason: str = Field(
        min_length=5,
        max_length=200,
        description="Why you are rewriting it. Recorded in your edit history.",
    )


class CoreMemoryAppendArgs(BaseModel):
    addition: str = Field(
        min_length=1,
        max_length=MAX_CORE_MEMORY_CHARS,
        description=(
            "One sentence to add to the end of your core memory. Use this for "
            "something newly true that does not replace anything — a new "
            "relationship, a goal you have taken on. If the block is already full "
            "this will fail and you should use core_memory_replace instead."
        ),
    )
    reason: str = Field(
        min_length=5,
        max_length=200,
        description="Why you are adding it. Recorded in your edit history.",
    )


def _shingles(value: str, window: int = _QUOTE_WINDOW) -> set[tuple[str, ...]]:
    """Overlapping word runs, for detecting a quotation rather than a paraphrase."""
    words = _WORD.findall(value.casefold())
    if len(words) < window:
        return set()
    return {tuple(words[index : index + window]) for index in range(len(words) - window + 1)}


def quotes_another_agent(block: str, private_texts: Sequence[str]) -> str | None:
    """The text quoted from another agent, or `None` if the block is clean.

    Compares runs of six words rather than whole strings or embeddings. Whole
    strings miss a block that copies half a sentence; embeddings would flag a
    paraphrase, and a paraphrase of a public fact is not a leak — two agents in
    one market *should* both know that Beta cut its price. What is not
    coincidence is six consecutive words in common with something only another
    agent was told.

    Returns the offending text so the refusal can name it: a model told only
    "that is not allowed" will try again with the same content reworded.
    """
    block_shingles = _shingles(block)
    if not block_shingles:
        return None
    for private in private_texts:
        overlap = block_shingles & _shingles(private)
        if overlap:
            return " ".join(next(iter(sorted(overlap))))
    return None


#: What only the named agent was told. A `dm` reaches its recipients too, so this
#: deliberately does **not** filter on visibility alone: it asks what memories
#: exist in this run that the editing agent does not hold.
_OTHERS_PRIVATE = sql_text(
    """
    SELECT text
    FROM memories
    WHERE run_id = :run_id
      AND agent_id <> :agent_id
      AND (provenance ->> 'visibility') IN ('private', 'dm')
      AND round <= :as_of
    LIMIT 500
    """
)


def core_memory_tools(db: Any) -> list[Tool[Any]]:
    """Build the core-memory tools against a database handle."""

    async def _guard(
        session: AsyncSession, scope: MemoryScope, candidate: str, round_number: int
    ) -> None:
        rows = (
            await session.execute(
                _OTHERS_PRIVATE,
                {
                    "run_id": scope.run_id,
                    "agent_id": scope.agent_id,
                    "as_of": round_number,
                },
            )
        ).all()
        quoted = quotes_another_agent(candidate, [row.text for row in rows])
        if quoted is not None:
            _log.warning(
                "core_memory.leak_refused",
                agent_id=scope.agent_id,
                round=round_number,
                quoted=quoted,
            )
            raise ToolFailure(
                "not_your_memory",
                f"That edit quotes something another actor was told privately "
                f'("{quoted}"). Your core memory is your own view: write only what '
                "you learned yourself.",
            )

    def _whose_turn() -> tuple[MemoryScope, int]:
        """Whose core memory this is, from the turn's ambient context.

        **Not an argument.** An agent that could name the block it was editing
        would be one hallucinated field away from writing into a rival's, and no
        amount of prompting prevents that — so the identity comes from the same
        `call_context` the tool-call key is built from, which the graph sets when
        it dispatches the turn. This is 5.1's rule ("the scope is never a
        parameter") applied to a tool, and it is the reason there is no
        `agent_id` in either argument model.
        """
        context = current_context()
        if context.run_id is None or context.agent_id is None:
            raise ToolFailure(
                "no_context",
                "This tool can only be called inside an agent's turn.",
            )
        return (
            MemoryScope(run_id=context.run_id, agent_id=context.agent_id),
            context.round or 0,
        )

    async def replace(args: CoreMemoryReplaceArgs, session: AsyncSession) -> Mapping[str, Any]:
        scope, round_number = _whose_turn()
        await _guard(session, scope, args.block, round_number)
        repository = MemoryRepository(session, scope)
        before = await repository.core_memory()
        after = await repository.write_core_memory(args.block, at_round=round_number)
        _log.info(
            "core_memory.replaced",
            agent_id=scope.agent_id,
            round=round_number,
            before_chars=len(before.block),
            after_chars=len(after.block),
            reason=args.reason,
        )
        return {
            "block": after.block,
            "characters": len(after.block),
            "remaining": MAX_CORE_MEMORY_CHARS - len(after.block),
            "replaced_characters": len(before.block),
            "reason": args.reason,
        }

    async def append(args: CoreMemoryAppendArgs, session: AsyncSession) -> Mapping[str, Any]:
        scope, round_number = _whose_turn()
        repository = MemoryRepository(session, scope)
        before = await repository.core_memory()
        separator = " " if before.block and not before.block.endswith(("\n", " ")) else ""
        candidate = f"{before.block}{separator}{args.addition}".strip()
        if len(candidate) > MAX_CORE_MEMORY_CHARS:
            # Refused rather than truncated: a self-summary cut mid-sentence is
            # worse than an edit that failed and said why, and the model has a
            # tool for exactly this case.
            raise ToolFailure(
                "block_full",
                f"Your core memory is {len(before.block)} of {MAX_CORE_MEMORY_CHARS} "
                f"characters and that addition needs {len(candidate)}. Use "
                "core_memory_replace to rewrite it more briefly instead.",
            )
        await _guard(session, scope, args.addition, round_number)
        after = await repository.write_core_memory(candidate, at_round=round_number)
        _log.info(
            "core_memory.appended",
            agent_id=scope.agent_id,
            round=round_number,
            added_chars=len(args.addition),
            after_chars=len(after.block),
            reason=args.reason,
        )
        return {
            "block": after.block,
            "characters": len(after.block),
            "remaining": MAX_CORE_MEMORY_CHARS - len(after.block),
            "reason": args.reason,
        }

    return [
        Tool(
            name="core_memory_replace",
            description=(
                "Rewrite your core memory from scratch. It is prepended to every "
                "prompt you send, so keep it to who you are, what you are trying to "
                "achieve, and the relationships that bear on your next decision. Use "
                "this when something you had written is no longer true."
            ),
            args=CoreMemoryReplaceArgs,
            handler=replace,
            mutates=True,
        ),
        Tool(
            name="core_memory_append",
            description=(
                "Add one sentence to the end of your core memory, for something "
                "newly true that does not replace anything you already wrote. Fails "
                "if the block is full; rewrite it with core_memory_replace then."
            ),
            args=CoreMemoryAppendArgs,
            handler=append,
            mutates=True,
        ),
    ]
