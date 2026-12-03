"""The provider-agnostic chat contract.

Deliberately narrow: text in, text out, with usage and timing. Tool calling and
structured output land in Phase 2, on top of `ChatProvider.chat_model`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from app.llm.registry import ModelSpec

Role = Literal["system", "user", "assistant"]

# Average English token is ~4 characters. Only used when a provider omits usage.
_CHARS_PER_TOKEN = 4

#: Also the value a fixed-sampling model collapses to, so its cache key is stable.
DEFAULT_TEMPERATURE = 0.2


def approx_tokens(value: str | int) -> int:
    """Rough token count from a string or a character count."""
    chars = value if isinstance(value, int) else len(value)
    return max(1, chars // _CHARS_PER_TOKEN)


@dataclass(frozen=True, slots=True)
class Sampling:
    """Decoding parameters. Frozen and hashable: doubles as the client cache key."""

    temperature: float = DEFAULT_TEMPERATURE
    max_output_tokens: int | None = None
    seed: int | None = None

    def for_spec(self, spec: ModelSpec) -> Sampling:
        """Reconcile against what this model can actually do.

        Drops a seed the model cannot honour and clamps an over-sized output
        request to the provider ceiling, so the client cache key always reflects
        the parameters the provider really received.
        """
        tokens = self.max_output_tokens
        if tokens is not None and spec.max_output_tokens is not None:
            tokens = min(tokens, spec.max_output_tokens)
        return Sampling(
            self.temperature if spec.supports_temperature else DEFAULT_TEMPERATURE,
            tokens,
            self.seed if spec.supports_seed else None,
        )


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Role
    content: str


@dataclass(frozen=True, slots=True)
class ChatRequest:
    messages: tuple[ChatMessage, ...]
    temperature: float = DEFAULT_TEMPERATURE
    max_output_tokens: int | None = None
    # Both are honoured only where the model declares support; see
    # `ModelSpec.supports_seed` / `supports_temperature`.
    seed: int | None = None
    timeout_s: float | None = None
    #: Hash of the prompt template that produced these messages (Phase 2.1).
    #: Part of the cache key, so editing a prompt invalidates its recordings.
    prompt_version: str | None = None
    #: Policy constraint, applied before cache lookup and provider admission.
    excluded_families: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("a chat request needs at least one message")
        if not 0.0 <= self.temperature <= 2.0:
            raise ValueError("temperature must be within [0, 2]")

    @property
    def prompt_chars(self) -> int:
        return sum(len(m.content) for m in self.messages)

    @property
    def sampling(self) -> Sampling:
        return Sampling(self.temperature, self.max_output_tokens, self.seed)


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int
    output_tokens: int
    #: True when the provider did not report usage and these are estimates.
    estimated: bool = False

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class ChatResponse:
    text: str
    model: str
    provider: str
    usage: Usage
    latency_ms: float
    finish_reason: str | None = None
    #: Output hit the token ceiling — callers that parse JSON must treat it as suspect.
    truncated: bool = False
    metadata: dict[str, object] = field(default_factory=dict)


@runtime_checkable
class ChatProvider(Protocol):
    """One model on one provider, ready to call."""

    @property
    def spec(self) -> ModelSpec: ...

    async def complete(self, request: ChatRequest) -> ChatResponse:
        """Run one completion, or raise an `LLMError` subclass."""
        ...
