"""The round graph's cross-run lifecycle seam, without a service dependency."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from app.domain.semantic import SemanticBatch


class SemanticMemoryLifecycle(Protocol):
    async def prepare_run(
        self,
        *,
        run_id: UUID,
        world_id: UUID,
        agents: Sequence[str],
        carry_memory: bool,
        semantic_seed: Sequence[SemanticBatch] | None = None,
    ) -> int: ...

    async def finish_run(
        self, *, run_id: UUID, world_id: UUID, agents: Sequence[str], final_round: int
    ) -> int: ...
