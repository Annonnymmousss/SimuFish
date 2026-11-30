"""Coalesced in-process wakeups; all event payloads remain in the durable journal."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID


class RunEventBus:
    def __init__(self) -> None:
        self._subscribers: dict[UUID, set[asyncio.Event]] = {}
        self._closed = False

    @property
    def subscriber_count(self) -> int:
        return sum(len(group) for group in self._subscribers.values())

    @contextmanager
    def subscribe(self, run_id: UUID) -> Iterator[asyncio.Event]:
        wakeup = asyncio.Event()
        if self._closed:
            wakeup.set()
            yield wakeup
            return
        self._subscribers.setdefault(run_id, set()).add(wakeup)
        try:
            yield wakeup
        finally:
            group = self._subscribers.get(run_id)
            if group is not None:
                group.discard(wakeup)
                if not group:
                    del self._subscribers[run_id]

    @property
    def closed(self) -> bool:
        return self._closed

    def notify(self, run_id: UUID) -> None:
        for wakeup in self._subscribers.get(run_id, ()):
            wakeup.set()

    def close(self) -> None:
        self._closed = True
        for group in self._subscribers.values():
            for wakeup in group:
                wakeup.set()
