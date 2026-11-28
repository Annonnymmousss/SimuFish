"""Build bounded perception from a run snapshot; no cursor writes or shared summaries."""

from __future__ import annotations

import hashlib
import json

from app.agents.consolidate import compact_span
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller
from app.domain.memory import MemoryScope
from app.domain.perception import (
    FeedSummary,
    PerceptionConfig,
    PerceptionSlice,
    plan_perception,
)
from app.domain.referee import RefereeConfig, RefereeState
from app.llm.budget import call_context
from app.llm.errors import BudgetExhaustedError, CacheMissError, LLMError


class PerceptionCompactionError(RuntimeError):
    """No bounded summary is available; do not advance the action cursor."""


class PerceptionService:
    def __init__(
        self,
        caller: StructuredCaller | LLMPipeline,
        *,
        config: PerceptionConfig | None = None,
        prompts: PromptRegistry | None = None,
    ) -> None:
        self._caller = caller
        self._config = config or PerceptionConfig()
        self._prompts = prompts or PromptRegistry()

    async def for_agent(
        self,
        run: RefereeConfig,
        state: RefereeState,
        *,
        agent_id: str,
        last_action_round: int | None = None,
    ) -> PerceptionSlice:
        # A trusted run manifest supplies the roster; the caller cannot swap one
        # recipient into the audience by inventing a candidate-specific roster.
        if run.run_id != state.run_id:
            raise ValueError("perception snapshot belongs to another run")
        if any(event.round > state.round_number for event in state.events):
            raise ValueError("perception snapshot contains uncommitted future events")
        profiles = {p.agent_id: p for p in run.world.agent_profiles}
        if agent_id not in profiles:
            raise ValueError("agent is absent from the run roster")
        round_number = state.round_number + 1
        scope = MemoryScope(run_id=run.run_id, agent_id=agent_id)
        plan = plan_perception(
            state.events,
            agent_id=agent_id,
            roster=tuple(profiles),
            round_number=round_number,
            last_action_round=last_action_round,
            config=self._config,
        )
        summary: FeedSummary | None = None
        if plan.overflow:
            text: str | None = None
            size = self._config.compaction_batch_size
            with call_context(run_id=scope.run_id, agent_id=agent_id, round=round_number):
                for offset in range(0, len(plan.overflow), size):
                    batch = plan.overflow[offset : offset + size]
                    lines = [event.model_dump_json() for event in batch]
                    if text is not None:
                        lines.insert(0, f"Earlier visible events, already summarized: {text}")
                    try:
                        result = await compact_span(
                            self._caller,
                            archetype=profiles[agent_id].archetype,
                            first_round=plan.overflow[0].round,
                            last_round=batch[-1].round,
                            lines=lines,
                            prompts=self._prompts,
                            raise_on_error=True,
                        )
                    except (BudgetExhaustedError, CacheMissError):
                        # Run-level stopping/replay failures retain their identity.
                        raise
                    except LLMError as exc:
                        raise PerceptionCompactionError("visible feed compaction failed") from exc
                    if result is None:
                        # Never replace a failed compaction with only the recent tail.
                        raise PerceptionCompactionError("visible feed compaction failed")
                    text = result.summary
            assert text is not None
            source = json.dumps(
                [event.model_dump(mode="json") for event in plan.overflow],
                sort_keys=True,
                separators=(",", ":"),
            )
            summary = FeedSummary(
                text=text,
                event_count=len(plan.overflow),
                first_round=plan.overflow[0].round,
                last_round=plan.overflow[-1].round,
                source_digest=hashlib.sha256(source.encode()).hexdigest(),
            )
        return PerceptionSlice(
            scope=scope,
            round_number=round_number,
            last_action_round=last_action_round,
            recent=plan.recent,
            summary=summary,
        )
