"""Tool call results and their identity.

In the domain because both the agents layer (which runs tools) and the
infrastructure layer (which logs them) need the same shapes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Self
from uuid import UUID


@dataclass(frozen=True, slots=True)
class ToolResult:
    """What a tool hands back. Never an exception.

    An agent loop that has to catch exceptions from tools ends up with one
    `try` per call site and no way to tell a bad argument from a dead database.
    A single envelope makes the failure part of the conversation instead: the
    model sees `error_code` and `message` and can correct itself.
    """

    ok: bool
    data: Mapping[str, Any] | None = None
    error_code: str | None = None
    #: Whether calling again with the same arguments could plausibly work.
    retryable: bool = False
    message: str | None = None

    @classmethod
    def succeeded(cls, **data: Any) -> Self:
        return cls(ok=True, data=data)

    @classmethod
    def failed(cls, error_code: str, message: str, *, retryable: bool = False) -> Self:
        return cls(ok=False, error_code=error_code, retryable=retryable, message=message)

    def as_payload(self) -> dict[str, Any]:
        """The JSON the model is shown. Omits empty fields to save tokens."""
        if self.ok:
            return {"ok": True, **(dict(self.data) if self.data else {})}
        return {
            "ok": False,
            "error_code": self.error_code,
            "retryable": self.retryable,
            "message": self.message,
        }


def hash_args(args: Mapping[str, Any]) -> str:
    """Stable fingerprint of a tool's arguments, independent of key order."""
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class ToolCallKey:
    """Identity of one tool call within a run.

    `(run, round, agent, tool, args)` is what makes a mutating tool idempotent:
    after a crash, LangGraph replays the round, and the write must not happen
    twice. Calls made outside a run (`run_id is None`) are not replayable and so
    are not deduplicated.
    """

    tool: str
    args_hash: str
    run_id: UUID | None = None
    round: int | None = None
    agent_id: str | None = None

    @property
    def replayable(self) -> bool:
        return self.run_id is not None
