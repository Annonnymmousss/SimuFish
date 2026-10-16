"""Shared repository plumbing."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession


class SQLAlchemyRepository:
    """Base for repositories bound to a single session/unit of work.

    Repositories never commit: the caller (service) owns the transaction boundary,
    which keeps multi-repository operations atomic.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @property
    def session(self) -> AsyncSession:
        return self._session

    async def flush(self) -> None:
        await self._session.flush()
