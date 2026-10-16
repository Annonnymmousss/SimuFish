"""Scenario use-cases."""

from __future__ import annotations

from uuid import UUID

from pydantic import ValidationError

from app.core.errors import DomainValidationError, NotFoundError
from app.core.logging import get_logger
from app.domain.scenario import Scenario, ScenarioDraft, ScenarioPatch
from app.infra.repositories.scenarios import ScenarioRepository

_log = get_logger("app.services.scenarios")


class ScenarioService:
    def __init__(self, repo: ScenarioRepository) -> None:
        self._repo = repo

    async def create(self, *, title: str, prompt: str, seed_docs: list[str]) -> Scenario:
        draft = _build(ScenarioDraft, title=title, prompt=prompt, seed_docs=tuple(seed_docs))
        scenario = await self._repo.add(draft)
        await self._repo.session.commit()
        _log.info("scenario.created", scenario_id=str(scenario.id), docs=scenario.seed_doc_count)
        return scenario

    async def get(self, scenario_id: UUID) -> Scenario:
        scenario = await self._repo.get(scenario_id)
        if scenario is None:
            raise NotFoundError(
                f"Scenario {scenario_id} does not exist.",
                details={"scenario_id": str(scenario_id)},
            )
        return scenario

    async def list_page(self, *, limit: int, offset: int) -> tuple[list[Scenario], int]:
        """A page of scenarios plus the unfiltered total, for pagination."""
        page = await self._repo.list_page(limit=limit, offset=offset)
        return page, await self._repo.count()

    async def update(
        self,
        scenario_id: UUID,
        *,
        title: str | None = None,
        prompt: str | None = None,
        seed_docs: list[str] | None = None,
    ) -> Scenario:
        patch = _build(
            ScenarioPatch,
            title=title,
            prompt=prompt,
            seed_docs=None if seed_docs is None else tuple(seed_docs),
        )
        scenario = await self._repo.update(scenario_id, patch.changes())
        if scenario is None:
            raise NotFoundError(f"Scenario {scenario_id} does not exist.")
        await self._repo.session.commit()
        _log.info("scenario.updated", scenario_id=str(scenario.id), fields=sorted(patch.changes()))
        return scenario

    async def delete(self, scenario_id: UUID) -> None:
        if not await self._repo.delete(scenario_id):
            raise NotFoundError(f"Scenario {scenario_id} does not exist.")
        await self._repo.session.commit()
        _log.info("scenario.deleted", scenario_id=str(scenario_id))


def _build[T](model: type[T], **kwargs: object) -> T:
    """Construct a domain object, translating pydantic errors into app errors."""
    try:
        return model(**kwargs)
    except ValidationError as exc:
        violations = exc.errors(include_url=False, include_input=False, include_context=False)
        raise DomainValidationError(
            "The scenario violates a domain rule.", details={"violations": violations}
        ) from exc
