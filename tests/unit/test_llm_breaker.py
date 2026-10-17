"""Circuit breakers: stop calling what is broken, and probe before trusting it again."""

from __future__ import annotations

from app.llm.breaker import BreakerRegistry, CircuitBreaker
from app.llm.errors import ProviderAuthError, ProviderUnavailableError, RateLimitedError


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def breaker(clock: FakeClock, **overrides: object) -> CircuitBreaker:
    return CircuitBreaker(name="model:test", clock=clock, **overrides)  # type: ignore[arg-type]


def test_opens_only_after_the_threshold() -> None:
    clock = FakeClock()
    circuit = breaker(clock, failure_threshold=3)
    for _ in range(2):
        circuit.record_failure(ProviderUnavailableError("down"))
    assert circuit.state == "closed" and circuit.allow()
    circuit.record_failure(ProviderUnavailableError("down"))
    assert circuit.state == "open" and not circuit.allow()


def test_an_auth_failure_opens_immediately() -> None:
    """A rejected key will not start working on the next call."""
    circuit = breaker(FakeClock(), failure_threshold=5)
    circuit.record_failure(ProviderAuthError("bad key"))
    assert circuit.state == "open"


def test_a_success_resets_the_failure_count() -> None:
    circuit = breaker(FakeClock(), failure_threshold=3)
    circuit.record_failure(RateLimitedError("429"))
    circuit.record_failure(RateLimitedError("429"))
    circuit.record_success()
    circuit.record_failure(RateLimitedError("429"))
    assert circuit.state == "closed"


def test_half_open_admits_exactly_one_probe() -> None:
    clock = FakeClock()
    circuit = breaker(clock, failure_threshold=1, cooldown_s=30)
    circuit.record_failure(ProviderUnavailableError("down"))

    clock.advance(31)
    assert circuit.state == "half_open"
    assert circuit.allow() is True
    assert circuit.allow() is False, "a second concurrent probe must be refused"


def test_a_successful_probe_closes_the_circuit() -> None:
    clock = FakeClock()
    circuit = breaker(clock, failure_threshold=1, cooldown_s=10)
    circuit.record_failure(ProviderUnavailableError("down"))
    clock.advance(11)
    circuit.allow()
    circuit.record_success()
    assert circuit.state == "closed"
    assert circuit.allow()


def test_cooldown_doubles_on_each_reopen_up_to_the_cap() -> None:
    clock = FakeClock()
    circuit = breaker(clock, failure_threshold=1, cooldown_s=10, max_cooldown_s=40)
    circuit.record_failure(ProviderUnavailableError("down"))
    assert circuit.current_cooldown_s == 10
    for expected in (20, 40, 40):
        clock.advance(circuit.current_cooldown_s + 1)
        circuit.allow()
        circuit.record_failure(ProviderUnavailableError("still down"))
        assert circuit.current_cooldown_s == expected


def test_retry_after_counts_down() -> None:
    clock = FakeClock()
    circuit = breaker(clock, failure_threshold=1, cooldown_s=30)
    circuit.record_failure(ProviderUnavailableError("down"))
    clock.advance(10)
    assert circuit.retry_after_s() == 20


# ------------------------------------------------------------------- two tiers


def test_a_failing_model_does_not_trip_its_whole_provider() -> None:
    clock = FakeClock()
    registry = BreakerRegistry(failure_threshold=2, provider_failure_threshold=10, clock=clock)
    for _ in range(2):
        registry.record_failure(provider="google", model="flash", error=RateLimitedError("429"))

    assert not registry.allow(provider="google", model="flash")
    # A sibling model on the same provider is still callable.
    assert registry.allow(provider="google", model="flash-lite")


def test_a_failing_provider_blocks_all_of_its_models() -> None:
    clock = FakeClock()
    registry = BreakerRegistry(failure_threshold=100, provider_failure_threshold=2, clock=clock)
    registry.record_failure(provider="google", model="flash", error=RateLimitedError("429"))
    registry.record_failure(provider="google", model="flash-lite", error=RateLimitedError("429"))

    assert not registry.allow(provider="google", model="flash")
    assert not registry.allow(provider="google", model="flash-lite")
    assert registry.allow(provider="groq", model="openai/gpt-oss-20b")


def test_a_refused_model_hands_back_the_provider_probe() -> None:
    """Otherwise a model-level outage silently consumes the provider's only probe."""
    clock = FakeClock()
    registry = BreakerRegistry(failure_threshold=1, provider_failure_threshold=1, clock=clock)
    registry.record_failure(provider="google", model="flash", error=RateLimitedError("429"))
    clock.advance(31)  # provider half-open, model still open? both are half-open now

    # Keep the model open while the provider is half-open.
    registry.model("flash").record_failure(RateLimitedError("429"))
    assert registry.allow(provider="google", model="flash") is False
    assert registry.provider("google").probing is False


def test_blocked_reason_names_the_tier_and_countdown() -> None:
    clock = FakeClock()
    registry = BreakerRegistry(failure_threshold=1, cooldown_s=30, clock=clock)
    registry.record_failure(provider="google", model="flash", error=RateLimitedError("429"))
    reason = registry.blocked_reason(provider="google", model="flash")
    assert reason and "circuit open" in reason
    assert registry.blocked_reason(provider="groq", model="other") is None


def test_snapshot_exposes_state_for_readiness() -> None:
    """One model failure opens that model only — the provider tier needs more evidence."""
    registry = BreakerRegistry(failure_threshold=1, provider_failure_threshold=8, clock=FakeClock())
    registry.record_failure(provider="google", model="flash", error=RateLimitedError("x"))
    assert registry.snapshot() == {"provider:google": "closed", "model:flash": "open"}
