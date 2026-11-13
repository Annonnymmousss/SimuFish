"""Reading an actor's standing self-summary, independent of the service framework."""

from typing import Protocol
from uuid import UUID

from app.domain.memory import CoreMemory


class CoreMemoryReader(Protocol):
    async def read_core_memory(self, *, run_id: UUID, agent_id: str) -> CoreMemory: ...
