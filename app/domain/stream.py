"""Inspector stream contracts. These records are not an agent's perception feed."""

from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from app.domain.broadcast import Value

StreamKind = Literal[
    "round_started",
    "action",
    "event",
    "belief_changed",
    "metrics",
    "round_done",
    "run_done",
    "error",
]


class StreamMessage(Value):
    key: str = Field(min_length=1, max_length=200)
    kind: StreamKind
    round_number: int = Field(ge=0)
    data: dict[str, Any]


class StreamRecord(StreamMessage):
    run_id: UUID
    sequence: int = Field(ge=1)

    @property
    def event_id(self) -> str:
        return f"{self.run_id}:{self.sequence}"

    def frame(self) -> str:
        # JSON escapes embedded line breaks; user text cannot inject SSE fields.
        return f"id: {self.event_id}\nevent: {self.kind}\ndata: {self.model_dump_json()}\n\n"


def cursor_for(run_id: UUID, header: str | None) -> int:
    if header is None:
        return 0
    try:
        owner, value = header.split(":")
        if UUID(owner) != run_id or not value.isascii() or not value.isdecimal():
            raise ValueError
        number = int(value)
        if not 1 <= number <= 2**63 - 1 or str(number) != value:
            raise ValueError
        return number
    except (ValueError, AttributeError) as error:
        raise ValueError("Last-Event-ID must identify an event in this run") from error
