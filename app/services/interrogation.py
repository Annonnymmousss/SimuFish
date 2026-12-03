"""Read-only agent interviews with namespace and historical citation gates."""

import json
import re
from uuid import UUID

from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from app.core.errors import DomainValidationError, NotFoundError
from app.domain.interrogation import AgentAnswer, AgentQuestion, InterrogationReply
from app.domain.memory import Memory, MemoryScope
from app.infra.repositories.memories import MemoryRepository
from app.llm.budget import call_context
from app.llm.errors import CacheMissError, LLMError
from app.memory.retrieval import Embedder, RetrievalRequest
from app.memory.scoring import RetrievalWeights
from app.services.personas import ScopedPersonaMemory
from app.services.runs import RunService

ABSTENTION = AgentAnswer(
    text="I cannot establish that from my retrieved memories at this round. "
    "I may not have received the message or retained the relevant evidence.",
    abstained=True,
)


def valid_answer(answer: AgentAnswer, memories: list[Memory]) -> bool:
    markers = re.findall(r"\[m:([^\]]*)\]", answer.text)
    ids = [str(item) for item in answer.memory_ids]
    if answer.abstained:
        return not ids and not markers
    allowed = {str(item.id) for item in memories}
    return bool(ids) and len(ids) == len(set(ids)) and set(markers) == set(ids) <= allowed


class InterrogationService:
    def __init__(
        self,
        runs: RunService,
        embedder: Embedder | None = None,
        *,
        caller: StructuredCaller | None = None,
    ) -> None:
        self.runs = runs
        self.embedder = embedder
        self.caller = caller or runs.pipeline

    async def scope(self, run_id: UUID, agent_id: str, round_number: int) -> MemoryScope:
        report = await self.runs.report(run_id)
        if agent_id not in report.run.world.agent_ids:
            raise NotFoundError("Agent not found in this run.")
        if not 0 <= round_number <= report.final_state.round_number:
            raise DomainValidationError("Round is outside the observed run horizon.")
        return MemoryScope(run_id=run_id, agent_id=agent_id)

    async def memory(
        self, run_id: UUID, agent_id: str, memory_id: UUID, round_number: int
    ) -> Memory:
        scope = await self.scope(run_id, agent_id, round_number)
        async with self.runs.db.session() as session:
            memory = await MemoryRepository(session, scope).get(memory_id)
        if memory is None or memory.round > round_number or not memory.was_valid_at(round_number):
            raise NotFoundError("Memory not available to this agent at this round.")
        return memory

    async def ask(self, run_id: UUID, agent_id: str, question: AgentQuestion) -> InterrogationReply:
        scope = await self.scope(run_id, agent_id, question.as_of_round)
        recalled = await ScopedPersonaMemory(
            self.runs.db,
            self.runs.pipeline,
            self.embedder,
            scope,
        ).recall(
            RetrievalRequest(query=question.question, as_of_round=question.as_of_round, limit=8),
            weights=RetrievalWeights(),
            trust={},
        )
        memories = [item.memory for item in recalled]
        answer = ABSTENTION
        if memories:
            data = json.dumps(
                {
                    "agent_id": agent_id,
                    "as_of_round": question.as_of_round,
                    "question": question.question,
                    "memories": [
                        {"id": str(m.id), "round": m.round, "text": m.text} for m in memories
                    ],
                },
                ensure_ascii=False,
            )
            prompt = PromptRegistry().render(
                "agent.interrogation",
                evidence=data.replace("{", "{{").replace("}", "}}"),
            )
            try:
                with call_context(run_id=run_id, agent_id=agent_id, round=question.as_of_round):
                    result = await run_structured(
                        self.caller,
                        task="report",
                        prompt=prompt,
                        output=AgentAnswer,
                        max_repairs=0,
                        max_output_tokens=1600,
                        temperature=0,
                    )
                response = result.response
                if response and not response.truncated and not response.metadata.get("truncated"):
                    # Re-read through the scoped repository: retrieved IDs alone are not authority.
                    cited = [
                        await self.memory(run_id, agent_id, mid, question.as_of_round)
                        for mid in result.value.memory_ids
                        if mid in {m.id for m in memories}
                    ]
                    if valid_answer(result.value, cited):
                        answer = result.value
            except CacheMissError:
                raise
            except (LLMError, NotFoundError):
                answer = ABSTENTION
        return InterrogationReply(
            run_id=run_id,
            agent_id=agent_id,
            as_of_round=question.as_of_round,
            answer=answer,
            citations=tuple(m for m in memories if m.id in answer.memory_ids),
            retrieval_mode="hybrid" if self.embedder else "degraded_recency",
        )
