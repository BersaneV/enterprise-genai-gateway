"""Resilience rules without IO: a circuit breaker driven by an injected clock and an exponential
backoff whose jitter is a pure function of (seed, attempt): tests and replays agree."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from enum import StrEnum

_MAX_DOUBLINGS = 60  # 2**60 seconds is already "never"; keeps the float arithmetic finite


class BreakerState(StrEnum):
    CLOSED = "closed"  # calls flow
    OPEN = "open"  # calls are refused until the window passes
    HALF_OPEN = "half_open"  # the window passed: one probe decides


class CircuitBreaker:
    """Opens after `failure_threshold` consecutive failures, refuses calls for `reset_seconds`, then
    lets exactly one probe through: its success closes the breaker, its failure reopens it for a
    whole new window. A probe that never reports back is replaced after another window."""

    def __init__(
        self, *, failure_threshold: int, reset_seconds: float, clock: Callable[[], float]
    ) -> None:
        if failure_threshold < 1 or reset_seconds <= 0:
            raise ValueError("failure_threshold must be >= 1 and reset_seconds > 0")
        self._threshold, self._reset, self._clock = failure_threshold, reset_seconds, clock
        self._failures = 0
        self._opened_at: float | None = None
        self._probe_since: float | None = None
        self._lock = threading.Lock()

    @property
    def state(self) -> BreakerState:
        with self._lock:
            return self._state()

    def _state(self) -> BreakerState:
        if self._opened_at is None:
            return BreakerState.CLOSED
        if self._clock() - self._opened_at >= self._reset:
            return BreakerState.HALF_OPEN
        return BreakerState.OPEN

    def allow(self) -> bool:
        with self._lock:
            state = self._state()
            if state is BreakerState.CLOSED:
                return True
            if state is BreakerState.OPEN:
                return False
            now = self._clock()
            if self._probe_since is None or now - self._probe_since >= self._reset:
                self._probe_since = now
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._failures, self._opened_at, self._probe_since = 0, None, None

    def record_failure(self) -> None:
        with self._lock:
            if self._opened_at is not None:  # a failed probe: a whole new window
                self._opened_at, self._probe_since = self._clock(), None
                return
            self._failures += 1
            if self._failures >= self._threshold:
                self._opened_at = self._clock()


def backoff_delay(
    attempt: int, *, base: float, cap: float, jitter: float = 0.5, seed: str = ""
) -> float:
    """Seconds to wait before retry number `attempt + 1` (attempt starts at 0): `base` doubling per
    attempt up to `cap`, then shortened by up to `jitter` of itself by a deterministic fraction
    taken from (seed, attempt). Different seeds (one per model) spread retries instead of syncing
    them; the same seed always gives the same schedule."""
    ceiling = min(cap, base * 2 ** min(attempt, _MAX_DOUBLINGS))
    digest = hashlib.sha256(f"{seed}:{attempt}".encode()).digest()
    unit = int.from_bytes(digest[:8], "big") / 2**64  # in [0, 1)
    return float(ceiling * (1 - jitter * unit))
