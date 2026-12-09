"""Oracle (5a, resilience): a provider that fails or stalls, fallback within a deadline, the circuit
breaker (opens after K failures, closes after the window; fake clock, nothing sleeps for real),
exponential backoff with deterministic jitter, the model cascade and streaming."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from doubles_gateway import FakeClock, FakeProvider, make_gateway

from genai_platform.application.gateway import AllModelsFailedError
from genai_platform.application.ports import LLMError
from genai_platform.domain.answers import Message
from genai_platform.domain.identity import Principal
from genai_platform.domain.resilience import BreakerState, CircuitBreaker, backoff_delay

ANA = Principal("ana", frozenset({"employee"}))
LEA = Principal("lea", frozenset({"compliance-analyst"}))
ASK = [Message("user", "What is the lockout rule?")]


def complete(call) -> str:  # type: ignore[no-untyped-def]
    return call.complete(ASK, system="s", max_tokens=32).text


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


# --- the breaker, alone ----------------------------------------------------------------------------


def test_the_breaker_opens_after_k_failures_and_closes_after_the_window(clock: FakeClock) -> None:
    breaker = CircuitBreaker(failure_threshold=3, reset_seconds=30, clock=clock.monotonic)
    assert breaker.state is BreakerState.CLOSED and breaker.allow()
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state is BreakerState.CLOSED and breaker.allow(), "K-1 failures keep it closed"
    breaker.record_failure()
    assert breaker.state is BreakerState.OPEN and not breaker.allow()
    clock.advance(29.9)
    assert breaker.state is BreakerState.OPEN and not breaker.allow()
    clock.advance(0.1)
    assert breaker.state is BreakerState.HALF_OPEN
    assert breaker.allow() and not breaker.allow(), "half-open lets exactly one probe through"
    breaker.record_success()
    assert breaker.state is BreakerState.CLOSED and breaker.allow()


def test_a_failed_probe_reopens_the_breaker_for_a_whole_new_window(clock: FakeClock) -> None:
    breaker = CircuitBreaker(failure_threshold=1, reset_seconds=10, clock=clock.monotonic)
    breaker.record_failure()
    clock.advance(10)
    assert breaker.allow()
    breaker.record_failure()
    assert breaker.state is BreakerState.OPEN
    clock.advance(9.9)
    assert not breaker.allow()
    clock.advance(0.1)
    assert breaker.allow()


def test_a_success_resets_the_failure_count(clock: FakeClock) -> None:
    breaker = CircuitBreaker(failure_threshold=2, reset_seconds=10, clock=clock.monotonic)
    for _ in range(5):
        breaker.record_failure()
        breaker.record_success()
    assert breaker.state is BreakerState.CLOSED


# --- backoff ---------------------------------------------------------------------------------------


def test_backoff_is_exponential_capped_and_deterministic() -> None:
    plain = [backoff_delay(a, base=0.1, cap=1.0, jitter=0.0) for a in range(6)]
    assert plain == pytest.approx([0.1, 0.2, 0.4, 0.8, 1.0, 1.0])
    jittered = [backoff_delay(a, base=0.1, cap=1.0, jitter=0.5, seed="m") for a in range(8)]
    assert jittered == [backoff_delay(a, base=0.1, cap=1.0, jitter=0.5, seed="m") for a in range(8)]
    for attempt, delay in enumerate(jittered):
        ceiling = min(1.0, 0.1 * 2**attempt)
        assert ceiling * 0.5 <= delay <= ceiling, "jitter shaves at most `jitter` of the delay"
    other = [backoff_delay(a, base=0.1, cap=1.0, jitter=0.5, seed="another") for a in range(8)]
    assert other != jittered, "the seed spreads clients that would otherwise retry in lockstep"


# --- the gateway -----------------------------------------------------------------------------------


def test_a_down_provider_falls_back_at_once(tmp_path: Path, clock: FakeClock) -> None:
    primary, backup = FakeProvider("small", mode="down"), FakeProvider("backup")
    gateway, _, _ = make_gateway(tmp_path, {"small": primary, "large": FakeProvider("large"), "backup": backup}, clock)  # fmt: skip
    call = gateway.open(ANA, "What is the lockout rule?")
    assert complete(call) == "Answer from backup [1]."
    info = call.info()
    assert (info.selected, info.model, info.fallbacks) == ("small", "backup", ("backup",))
    assert len(primary.calls) == 1 and clock.sleeps == [], "one attempt per model: nothing to wait"


def test_a_stalled_provider_is_abandoned_and_the_fallback_answers_within_the_deadline(
    tmp_path: Path, clock: FakeClock
) -> None:
    slow = FakeProvider("small", mode="slow")
    providers = {"small": slow, "large": FakeProvider("large"), "backup": FakeProvider("backup")}
    gateway, _, _ = make_gateway(tmp_path, providers, clock, resilience={"call_timeout_ms": 150})
    call = gateway.open(ANA, "What is the lockout rule?")
    started = time.monotonic()
    try:
        text = complete(call)
    finally:
        slow.release()
    elapsed = time.monotonic() - started
    assert text == "Answer from backup [1]."
    assert 0.1 <= elapsed < 2.0, f"fallback took {elapsed:.2f}s for a 150 ms deadline"
    assert call.info().fallbacks == ("backup",)


def test_retries_on_the_same_model_wait_the_deterministic_backoff(tmp_path: Path, clock: FakeClock) -> None:  # fmt: skip
    flaky = FakeProvider("small", fail_first=2)
    gateway, _, _ = make_gateway(
        tmp_path, {"small": flaky, "large": FakeProvider("large"), "backup": FakeProvider("backup")}, clock,
        resilience={"attempts_per_model": 3, "breaker_failures": 10},
    )  # fmt: skip
    call = gateway.open(ANA, "What is the lockout rule?")
    assert complete(call) == "Answer from small [1]."
    assert len(flaky.calls) == 3 and call.info().fallbacks == ()
    expected = [backoff_delay(a, base=0.2, cap=5.0, jitter=0.5, seed="small") for a in (0, 1)]
    assert clock.sleeps == pytest.approx(expected), "the jitter seed of a model is its name"
    assert expected[1] > expected[0]


def test_the_breaker_stops_calling_a_failing_model_and_probes_it_after_the_window(
    tmp_path: Path, clock: FakeClock
) -> None:
    primary, backup = FakeProvider("small", mode="down"), FakeProvider("backup")
    gateway, _, _ = make_gateway(
        tmp_path, {"small": primary, "large": FakeProvider("large"), "backup": backup}, clock,
        resilience={"breaker_failures": 2, "breaker_reset_seconds": 30},
    )  # fmt: skip
    for _ in range(2):
        assert complete(gateway.open(ANA, "q one two")) == "Answer from backup [1]."
    assert gateway.breaker_state("small") is BreakerState.OPEN and len(primary.calls) == 2

    call = gateway.open(ANA, "q one two")
    assert complete(call) == "Answer from backup [1]."
    assert len(primary.calls) == 2, "an open breaker means the model is not even called"
    assert call.info().fallbacks == ("backup",)

    clock.advance(29)
    complete(gateway.open(ANA, "q one two"))
    assert len(primary.calls) == 2
    clock.advance(1)  # window over: one probe
    complete(gateway.open(ANA, "q one two"))
    assert len(primary.calls) == 3 and gateway.breaker_state("small") is BreakerState.OPEN

    primary.mode = "ok"
    clock.advance(30)
    call = gateway.open(ANA, "q one two")
    assert complete(call) == "Answer from small [1]."
    assert gateway.breaker_state("small") is BreakerState.CLOSED and call.info().fallbacks == ()


def test_the_cascade_walks_the_models_in_order_and_reports_every_step(tmp_path: Path, clock: FakeClock) -> None:  # fmt: skip
    providers = {"small": FakeProvider("small", mode="down"), "large": FakeProvider("large", mode="down"),
                 "backup": FakeProvider("backup")}  # fmt: skip
    gateway, _, _ = make_gateway(tmp_path, providers, clock)
    call = gateway.open(LEA, "q one two")
    assert complete(call) == "Answer from backup [1]."
    info = call.info()
    assert info.cascade == ("large", "backup") and info.fallbacks == ("large", "backup")
    assert info.model == "backup"


def test_every_model_failing_is_one_clear_error(tmp_path: Path, clock: FakeClock) -> None:
    providers = {n: FakeProvider(n, mode="down") for n in ("small", "large", "backup")}
    gateway, _, _ = make_gateway(tmp_path, providers, clock)
    with pytest.raises(AllModelsFailedError, match=r"small.*large.*backup") as caught:
        complete(gateway.open(LEA, "q one two"))
    assert isinstance(caught.value, LLMError), "the API keeps answering 502 for it"


def test_a_fallback_is_never_a_model_the_role_may_not_use(tmp_path: Path, clock: FakeClock) -> None:
    large = FakeProvider("large")
    providers = {"small": FakeProvider("small", mode="down"), "large": large, "backup": FakeProvider("backup", mode="down")}  # fmt: skip
    gateway, _, _ = make_gateway(tmp_path, providers, clock)
    with pytest.raises(AllModelsFailedError) as caught:
        complete(gateway.open(ANA, "q one two"))
    assert large.calls == [] and "large" not in str(caught.value)


def test_a_stream_that_fails_before_its_first_chunk_falls_back(tmp_path: Path, clock: FakeClock) -> None:  # fmt: skip
    providers = {"small": FakeProvider("small", mode="down"), "large": FakeProvider("large"), "backup": FakeProvider("backup")}  # fmt: skip
    gateway, _, _ = make_gateway(tmp_path, providers, clock)
    call = gateway.open(ANA, "q one two")
    assert "".join(call.stream(ASK, system="s", max_tokens=32)).strip() == "Answer from backup [1]."
    assert call.info().model == "backup"


def test_a_stream_that_breaks_midway_is_not_switched_to_another_model(tmp_path: Path, clock: FakeClock) -> None:  # fmt: skip
    broken = FakeProvider("small", mode="breaks_midway")
    backup = FakeProvider("backup")
    gateway, _, _ = make_gateway(tmp_path, {"small": broken, "large": FakeProvider("large"), "backup": backup}, clock)  # fmt: skip
    chunks: Iterator[str] = gateway.open(ANA, "q one two").stream(ASK, system="s", max_tokens=32)
    assert next(chunks) == "first words "
    with pytest.raises(LLMError):
        next(chunks)
    assert backup.calls == [], "words already sent cannot be taken back: the failure is reported"


def test_every_attempt_feeds_the_metrics(tmp_path: Path, clock: FakeClock) -> None:
    ok = FakeProvider("small", latency=0.5, clock=clock, tokens=(100, 20))
    gateway, metrics, _ = make_gateway(tmp_path, {"small": ok, "large": FakeProvider("large"), "backup": FakeProvider("backup")}, clock)  # fmt: skip
    complete(gateway.open(ANA, "q one two"))
    seen = metrics.snapshot()["small"]
    assert (seen.samples, seen.error_rate) == (1, 0.0)
    assert seen.latency_ms == pytest.approx(500)
    assert (seen.input_tokens, seen.output_tokens) == (100, 20)
