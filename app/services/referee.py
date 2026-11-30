"""One transaction per round; no model or network call inside the critical section."""

from uuid import UUID

from app.domain.actions import ActionContext
from app.domain.referee import (
    RefereeConfig,
    RefereeState,
    RoundRequest,
    RoundResult,
    RuleEngine,
    action_context,
    resolve_round,
)
from app.infra.db import Database
from app.infra.models import ManagedRunRow
from app.infra.repositories.broadcast import BroadcastRepository
from app.infra.repositories.referee import RefereeRepository


class RoundConflict(ValueError):
    """A committed round cannot be replaced with another set of decisions."""


class RefereeService:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def initialize(self, config: RefereeConfig) -> RefereeState:
        config = RefereeConfig.model_validate_json(config.model_dump_json())
        async with self._db.session() as session:
            repo = RefereeRepository(session, config.run_id)
            await repo.initialize(config)
            _, state = await repo.load()
            await session.commit()
            return state

    async def state(self, run_id: UUID) -> RefereeState:
        async with self._db.session() as session:
            _, state = await RefereeRepository(session, run_id).load(lock=True)
            return state

    async def admission(self, run_id: UUID, actor: str) -> tuple[ActionContext, RuleEngine]:
        async with self._db.session() as session:
            config, state = await RefereeRepository(session, run_id).load(lock=True)
            return action_context(config, state, actor, state.round_number + 1), RuleEngine(
                config, state, actor
            )

    async def resolve(self, request: RoundRequest) -> RoundResult:
        request = RoundRequest.model_validate_json(request.model_dump_json())
        async with self._db.session() as session:
            repo = RefereeRepository(session, request.run_id)
            config, state = await repo.load(lock=True)
            previous = await repo.receipt(request.round_number)
            if previous is not None:
                if previous.fingerprint != request.fingerprint:
                    raise RoundConflict("committed round has different actions")
                return previous
            if await session.get(ManagedRunRow, request.run_id) is not None:
                raise RoundConflict("managed runs resolve through their checkpointed worker")
            if await BroadcastRepository(session, request.run_id).has_rounds():
                raise RoundConflict(
                    "run uses snapshot/broadcast lifecycle; resolve through BroadcastService"
                )
            result = resolve_round(config, state, request)
            await repo.save(result)
            await session.commit()
            return result
