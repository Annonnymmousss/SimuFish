"""The scoped memory capability a persona needs; implementations live in services."""

from collections.abc import Mapping, Sequence
from typing import Protocol

from app.domain.memory import CoreMemory, Memory, MemoryScope
from app.memory.beliefs import BeliefChange
from app.memory.retrieval import RetrievalRequest, Retrieved
from app.memory.scoring import RetrievalWeights


class PersonaMemory(Protocol):
    @property
    def scope(self) -> MemoryScope: ...

    async def recall(
        self, request: RetrievalRequest, *, weights: RetrievalWeights, trust: Mapping[str, float]
    ) -> Sequence[Retrieved]: ...

    async def core(self) -> CoreMemory: ...

    async def revise(
        self,
        evidence: Sequence[Memory],
        *,
        round_number: int,
        skepticism: float,
        trust: Mapping[str, float],
    ) -> Sequence[BeliefChange]: ...
