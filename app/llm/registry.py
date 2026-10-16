"""Declared model specs.

Phase 0: a validated, in-process registry (no network, no provider SDKs). Phase 1
attaches provider adapters, token buckets and failover chains to these specs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Provider = Literal["google", "groq", "ollama"]
Task = Literal["world_build", "persona_turn", "importance", "reflection", "report", "judge"]


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """Capabilities and free-tier limits of one model, as documented by its provider."""

    name: str
    provider: Provider
    context_tokens: int
    supports_tools: bool
    supports_structured_output: bool
    rpm: int | None = None
    tpm: int | None = None
    rpd: int | None = None

    def __post_init__(self) -> None:
        if self.context_tokens <= 0:
            raise ValueError(f"{self.name}: context_tokens must be positive")


MODEL_SPECS: dict[str, ModelSpec] = {
    "gemini-2.5-flash": ModelSpec(
        name="gemini-2.5-flash",
        provider="google",
        context_tokens=1_048_576,
        supports_tools=True,
        supports_structured_output=True,
        rpm=10,
        tpm=250_000,
        rpd=500,
    ),
    "gemini-2.5-flash-lite": ModelSpec(
        name="gemini-2.5-flash-lite",
        provider="google",
        context_tokens=1_048_576,
        supports_tools=True,
        supports_structured_output=True,
        rpm=15,
        tpm=250_000,
        rpd=1_000,
    ),
    "openai/gpt-oss-20b": ModelSpec(
        name="openai/gpt-oss-20b",
        provider="groq",
        context_tokens=131_072,
        supports_tools=True,
        supports_structured_output=True,
        rpm=30,
        tpm=None,
        rpd=1_000,
    ),
    "qwen3:8b": ModelSpec(
        name="qwen3:8b",
        provider="ollama",
        context_tokens=32_768,
        supports_tools=True,
        supports_structured_output=True,
    ),
}

# Which model each kind of work prefers (PRD 11: Gemini for structured work,
# Groq for the high-RPM persona fan-out, a different family for judging).
TASK_MODELS: dict[Task, str] = {
    "world_build": "gemini-2.5-flash",
    "persona_turn": "openai/gpt-oss-20b",
    "importance": "gemini-2.5-flash-lite",
    "reflection": "gemini-2.5-flash-lite",
    "report": "gemini-2.5-flash",
    "judge": "openai/gpt-oss-20b",
}


class ModelRegistry:
    """Validated lookup over `MODEL_SPECS`, warmed at application startup."""

    def __init__(self, specs: dict[str, ModelSpec] | None = None) -> None:
        self._specs = dict(specs or MODEL_SPECS)

    def warm(self) -> int:
        """Validate the registry and the task map. Returns the number of models."""
        for task, model in TASK_MODELS.items():
            if model not in self._specs:
                raise ValueError(f"task {task!r} maps to unknown model {model!r}")
        return len(self._specs)

    def get(self, name: str) -> ModelSpec:
        try:
            return self._specs[name]
        except KeyError as exc:
            raise ValueError(f"unknown model {name!r}") from exc

    def for_task(self, task: Task) -> ModelSpec:
        return self.get(TASK_MODELS[task])

    def names(self) -> list[str]:
        return sorted(self._specs)
