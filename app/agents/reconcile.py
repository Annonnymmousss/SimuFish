"""Reconciliation: what a new observation does to what an agent already believes.

This is the decision that separates a memory store from a log. Appending every
observation is cheap and makes an agent worse over twenty rounds: retrieval ends
up returning the price from round 3 and the price from round 11 with equal
confidence, and the agent has no way to tell which is current. Mem0's framing —
`ADD / UPDATE / DELETE / NOOP` against the nearest neighbours — is the one used
here, with two local commitments:

* **The reason is stored, not just the decision.** `provenance.decision_reason`
  goes into the memory row, so the decision inspector can show a human *why* a
  memory was retired, and an eval can grade the judgement rather than only its
  effect. A decision with no reason is unauditable, and this is the subsystem
  most likely to be quietly wrong.

* **Superseding is closing, never deleting.** `UPDATE` and `DELETE` both set the
  old memory's `valid_to` and point `superseded_by` at the new one. The row stays,
  which is what keeps "what did this agent believe in round 5" answerable after
  round 11 has corrected it — and that question is the whole reason 5.1 gave
  memories two clocks.

The default when unsure is `ADD`, and the prompt says so. The asymmetry is
deliberate: a near-duplicate costs a row and a little retrieval noise, while a
wrong `NOOP` silently discards something the agent saw and a wrong `UPDATE`
retires a memory that was still true.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from app.core.logging import get_logger
from app.domain.memory import Memory
from app.llm.errors import BudgetExhaustedError, CacheMissError, LLMError
from app.memory.write import Reconciliation

_log = get_logger("app.agents.reconcile")

_MIN_REASON_CHARS = 10


class ReconcileDecision(BaseModel):
    """The model's answer, before it is checked against the neighbours it saw."""

    decision: Literal["ADD", "UPDATE", "DELETE", "NOOP"]
    #: 1-based index into the neighbour list, as shown in the prompt. Models count
    #: from one when reading a numbered list, and asking for a UUID instead
    #: invites a hallucinated one that points at no row at all.
    target: int | None = None
    reason: str = Field(min_length=_MIN_REASON_CHARS, max_length=200)


def _target_is_named_when_required(count: int) -> object:
    """Gate 2: a replacement that does not say what it replaces cannot be applied.

    Checked here rather than tolerated downstream, because the alternative is a
    writer that silently downgrades UPDATE to ADD — which would leave the agent
    holding both the old price and the new one, the exact failure reconciliation
    exists to prevent, while the logs claim it was handled.
    """

    def check(value: ReconcileDecision) -> list[str]:
        needs_target = value.decision in ("UPDATE", "DELETE")
        if needs_target and value.target is None:
            return [
                f"{value.decision} must name the index of the memory it replaces, "
                f"between 1 and {count}"
            ]
        if needs_target and not 1 <= (value.target or 0) <= count:
            return [f"target {value.target} is not one of the {count} memories listed"]
        if not needs_target and value.target is not None:
            return [f"{value.decision} replaces nothing, so it must not name a target"]
        return []

    return check


def _render_neighbours(neighbours: Sequence[tuple[Memory, float]]) -> str:
    return "\n".join(
        f"{index + 1}. (round {memory.round}, distance {distance:.2f}) {memory.text}"
        for index, (memory, distance) in enumerate(neighbours)
    )


class LLMReconciler:
    """`Reconciler` for the write path: one call per candidate with neighbours."""

    def __init__(
        self,
        caller: StructuredCaller | LLMPipeline,
        *,
        prompts: PromptRegistry | None = None,
        max_repairs: int = 2,
    ) -> None:
        self._caller = caller
        self._prompts = prompts or PromptRegistry()
        self._max_repairs = max_repairs

    async def decide(
        self, candidate: str, neighbours: Sequence[tuple[Memory, float]]
    ) -> Reconciliation:
        """Decide, and resolve the model's index back to a memory id.

        The writer is never handed an index: it is handed the id of a row that
        was actually in the list the model was shown. An index that survived the
        check above cannot point outside the list, so the resolution here cannot
        invent a target.
        """
        if not neighbours:
            return Reconciliation(decision="ADD", reason="nothing held to reconcile against")
        prompt = self._prompts.render(
            "memory.reconcile",
            candidate=candidate,
            neighbours=_render_neighbours(neighbours),
        )
        try:
            result = await run_structured(
                self._caller,
                task="reconcile",
                prompt=prompt,
                output=ReconcileDecision,
                checks=[_target_is_named_when_required(len(neighbours))],  # type: ignore[list-item]
                # Degrading to ADD rather than NOOP: keeping a near-duplicate is
                # recoverable, discarding an observation is not.
                fallback=lambda: ReconcileDecision(
                    decision="ADD",
                    reason="Could not reconcile reliably; stored rather than discarded.",
                ),
                max_repairs=self._max_repairs,
                temperature=0.0,
                max_output_tokens=600,
                prompts=self._prompts,
            )
        except (BudgetExhaustedError, CacheMissError):
            raise
        except LLMError as exc:
            _log.warning(
                "reconcile.unavailable",
                neighbours=len(neighbours),
                error=f"{type(exc).__name__}: {exc.code}",
            )
            return Reconciliation(
                decision="ADD",
                reason="Stored without reconciling: model reconciliation was unavailable.",
            )
        decision = result.value
        target = (
            neighbours[decision.target - 1][0].id
            if decision.target is not None and decision.decision in ("UPDATE", "DELETE")
            else None
        )
        return Reconciliation(decision=decision.decision, reason=decision.reason, target_id=target)
