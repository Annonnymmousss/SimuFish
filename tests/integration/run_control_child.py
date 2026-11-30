"""Recovery harness: a real worker that SIGKILLs itself after round 7 commits."""

import asyncio
import os
import signal
import sys
from typing import Any
from uuid import UUID

from app.agents.graph.checkpointer import checkpointer
from app.core.config import Settings
from app.infra.db import Database
from app.infra.event_bus import RunEventBus
from app.services.broadcast import BroadcastService
from app.services.memory import MemoryService
from app.services.runs import RunService

from tests.integration.test_broadcast import pipeline_for
from tests.integration.test_execution import Turns


class CrashBroadcast(BroadcastService):
    async def retry_memory(self, run_id, round_number):
        result = await super().retry_memory(run_id, round_number)
        if round_number == 7:
            # No exception/finally/lease cleanup: the durable acknowledgement has
            # landed but the containing graph node has not checkpointed its return.
            os.kill(os.getpid(), signal.SIGKILL)
        return result


class CrashMemory:
    def __init__(self, memory):
        self.memory = memory

    async def write_round(self, **kwargs):
        result = await self.memory.write_round(**kwargs)
        if kwargs["round_number"] == 7:
            os.kill(os.getpid(), signal.SIGKILL)
        return result


async def main():
    settings = Settings(database_url=sys.argv[1])
    db = Database(settings.database_url)
    pipeline, _ = pipeline_for(db)
    async with checkpointer(settings) as saver:
        turns: Any = Turns()
        memory = MemoryService(db, pipeline, embedder=None)
        broadcast = (
            CrashBroadcast(db, pipeline, memory)
            if sys.argv[3] == "after_ack"
            else BroadcastService(db, pipeline, CrashMemory(memory))
        )
        service = RunService(
            db,
            pipeline,
            turns,
            broadcast,
            saver,
            bus=RunEventBus(),
        )
        await service.work(UUID(sys.argv[2]))
    await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
