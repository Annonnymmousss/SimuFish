"""Declared model capabilities, limits, prices — and which model does which job.

Everything the rest of the app knows about a model comes from here: no provider
names or model strings are hardcoded anywhere else.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from zoneinfo import ZoneInfo

from app.llm.errors import ModelNotAvailableError

Provider = Literal["google", "groq", "ollama"]
Task = Literal[
    "world_build",
    "persona_turn",
    "importance",
    # Deciding what a new observation does to what an agent already believes.
    # Its own task rather than part of `importance` because it is the most
    # frequent call in the system — once per candidate memory per agent, where
    # importance is once per archetype — so its model and its admission
    # priority need to be tunable without moving the scorer too.
    "reconcile",
    "reflection",
    "narration",
    "report",
    "critic",
    "judge",
]


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """Capabilities, free-tier limits and list prices of one model.

    Free-tier limits are what the Phase 1.2 token buckets enforce. Prices are
    list prices (USD per 1k tokens, verified 2026-10) used only to report what a
    run *would* cost on a paid tier — we run on free tiers, so actual spend is $0.
    """

    name: str
    provider: Provider
    #: Model family. A judge must come from a different family than the generator
    #: it grades, so this is a correctness-relevant field, not documentation.
    family: str
    context_tokens: int
    #: Provider ceiling on one completion — a request asking for more is a bug.
    max_output_tokens: int | None = None
    supports_tools: bool = False
    supports_structured_output: bool = False
    supports_seed: bool = False
    #: Some models (e.g. Gemini Flash-Lite) use fixed sampling and silently
    #: ignore temperature/top_p. Phase 9 gives personas distinct temperatures and
    #: Phase 11 varies it in the robustness audit, so this has to be declared.
    supports_temperature: bool = True
    free_tier: bool = True
    rpm: int | None = None
    tpm: int | None = None
    rpd: int | None = None
    price_per_1k_input: float = 0.0
    price_per_1k_output: float = 0.0
    #: Timezone whose midnight resets the request-per-day allowance. Gemini's
    #: free tier rolls over at midnight US Pacific; assume UTC elsewhere.
    rpd_reset_tz: str = "UTC"

    def __post_init__(self) -> None:
        if self.context_tokens <= 0:
            raise ValueError(f"{self.name}: context_tokens must be positive")
        if self.free_tier and self.provider != "ollama" and not (self.rpm and self.rpd):
            raise ValueError(f"{self.name}: free-tier models must declare rpm and rpd")

    def notional_cost_usd(self, input_tokens: int, output_tokens: int) -> float:
        """What these tokens would cost on the paid tier."""
        return (
            input_tokens * self.price_per_1k_input + output_tokens * self.price_per_1k_output
        ) / 1000


MODEL_SPECS: dict[str, ModelSpec] = {
    # Free-tier RPM/TPM/RPD are per project and Google only publishes them in AI
    # Studio, so the Gemini figures are conservative working values. The buckets
    # enforce exactly what is written here — they do not adapt at runtime — so a
    # number that is too generous is a real bug, which is how the Groq TPM below
    # was found.
    # Verified callable 2026-10-17: the 2.5-* models are retired for new keys and
    # the 3.x models are served on the v1 path, not v1beta.
    "gemini-3.8-flash": ModelSpec(
        name="gemini-3.8-flash",
        provider="google",
        family="gemini",
        context_tokens=1_048_576,
        max_output_tokens=65_536,
        supports_tools=True,
        supports_structured_output=True,
        supports_seed=True,
        rpm=5,
        tpm=250_000,
        rpd=20,  # tiny: reserved for the few highest-value structured calls
        price_per_1k_input=0.00075,
        price_per_1k_output=0.00375,
        rpd_reset_tz="America/Los_Angeles",
    ),
    "gemini-3.5-flash-lite": ModelSpec(
        name="gemini-3.5-flash-lite",
        provider="google",
        family="gemini",
        context_tokens=1_048_576,
        max_output_tokens=65_536,
        supports_tools=True,
        supports_structured_output=True,
        supports_seed=True,
        supports_temperature=False,  # fixed sampling: temperature is ignored
        rpm=15,
        tpm=250_000,
        rpd=500,  # the Google-side workhorse
        price_per_1k_input=0.00030,
        price_per_1k_output=0.00250,
        rpd_reset_tz="America/Los_Angeles",
    ),
    "openai/gpt-oss-20b": ModelSpec(
        name="openai/gpt-oss-20b",
        provider="groq",
        family="gpt-oss",
        context_tokens=131_072,
        max_output_tokens=32_768,
        supports_tools=True,
        supports_structured_output=True,
        supports_seed=True,
        rpm=30,
        # 8k, not the 200k first assumed: Groq reports the truth in its own
        # `x-ratelimit-limit-tokens` header, and a single large prompt gets a 413.
        tpm=8_000,
        rpd=1_000,
        price_per_1k_input=0.000075,
        price_per_1k_output=0.00030,
    ),
    "qwen3:8b": ModelSpec(
        name="qwen3:8b",
        provider="ollama",
        family="qwen",
        context_tokens=32_768,
        max_output_tokens=8_192,
        supports_tools=True,
        supports_structured_output=True,
        supports_seed=True,
    ),
}

#: Which model each kind of work prefers (PRD 11): Gemini for structured work,
#: Groq for the persona fan-out where RPM is the binding constraint, and a judge
#: from a different family than the persona turns it grades.
TASK_MODELS: dict[Task, str] = {
    "world_build": "gemini-3.8-flash",
    "persona_turn": "openai/gpt-oss-20b",
    "narration": "openai/gpt-oss-20b",
    "importance": "gemini-3.5-flash-lite",
    "reconcile": "gemini-3.5-flash-lite",
    "reflection": "gemini-3.5-flash-lite",
    "report": "gemini-3.8-flash",
    "critic": "openai/gpt-oss-20b",
    "judge": "gemini-3.5-flash-lite",
}

#: Admission priority when capacity is short: lower is served first. The order
#: is "what blocks the simulation loop" — a persona turn holds up the round,
#: a reflection can wait, a report is written after the run is already over.
TASK_PRIORITY: dict[Task, int] = {
    "persona_turn": 10,
    "narration": 50,
    "world_build": 20,
    "importance": 30,
    # After importance, which feeds it, and before reflection: the next round's
    # retrieval reads what this writes, so it holds up the loop.
    "reconcile": 35,
    "reflection": 40,
    "judge": 50,
    "report": 60,
    "critic": 60,
}

#: Failover order when the preferred model cannot serve a request. Hosted free
#: tiers first (better quality), local Ollama last (unlimited but slow).
FAILOVER_ORDER: tuple[Provider, ...] = ("google", "groq", "ollama")

#: Used when one provider is forced for the whole app (SIMUFISH_LLM_PROVIDER_OVERRIDE),
#: e.g. `ollama` to iterate on prompts without touching a free-tier quota.
PROVIDER_DEFAULTS: dict[Provider, str] = {
    "google": "gemini-3.5-flash-lite",
    "groq": "openai/gpt-oss-20b",
    "ollama": "qwen3:8b",
}


class ModelRegistry:
    """Validated lookup over the declared specs."""

    def __init__(self, specs: dict[str, ModelSpec] | None = None) -> None:
        self._specs = dict(specs if specs is not None else MODEL_SPECS)

    def warm(self) -> int:
        """Validate the registry and both policy maps. Returns the model count."""
        for task, model in TASK_MODELS.items():
            if model not in self._specs:
                raise ValueError(f"task {task!r} maps to unknown model {model!r}")
        for provider, model in PROVIDER_DEFAULTS.items():
            if model not in self._specs:
                raise ValueError(f"provider {provider!r} defaults to unknown model {model!r}")
            if self._specs[model].provider != provider:
                raise ValueError(f"provider {provider!r} defaults to another provider's model")
        if self.for_task("judge").family == self.for_task("persona_turn").family:
            raise ValueError("the judge must come from a different family than persona turns")
        if self.for_task("critic").family == self.for_task("report").family:
            raise ValueError("the report Critic must differ from the report model family")
        if missing := set(TASK_MODELS) - set(TASK_PRIORITY):
            raise ValueError(f"tasks without an admission priority: {sorted(missing)}")
        for spec in self._specs.values():
            ZoneInfo(spec.rpd_reset_tz)  # fail at startup, not at the reset boundary
        return len(self._specs)

    def get(self, name: str) -> ModelSpec:
        try:
            return self._specs[name]
        except KeyError as exc:
            raise ModelNotAvailableError(f"Unknown model {name!r}.", model=name) from exc

    def for_task(self, task: Task) -> ModelSpec:
        return self.get(TASK_MODELS[task])

    def resolve(self, task: Task, *, override: Provider | None = None) -> ModelSpec:
        """The model for a task, honouring a whole-app provider override.

        With an override, the task's own model wins if it already belongs to that
        provider; otherwise the provider's default model is used.
        """
        preferred = self.for_task(task)
        if override is None or preferred.provider == override:
            return preferred
        return self.get(PROVIDER_DEFAULTS[override])

    def names(self) -> list[str]:
        return sorted(self._specs)

    def by_provider(self, provider: Provider) -> list[ModelSpec]:
        return [s for s in self._specs.values() if s.provider == provider]
