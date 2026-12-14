"""Fixed-window usage limits: how much one user may spend per window, and when the window ends."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Limit:
    amount: int
    window_seconds: int

    def __post_init__(self) -> None:
        if self.amount < 1 or self.window_seconds < 1:
            raise ValueError("a limit needs amount >= 1 and window_seconds >= 1")


@dataclass(frozen=True)
class UsagePolicy:
    tokens: Limit | None = None  # model tokens (input + output) per user per window
    requests: Limit | None = None  # API requests per user per window


def window_start(now: float, window_seconds: int) -> int:
    return int(now // window_seconds) * window_seconds


def retry_after(now: float, window_seconds: int) -> int:
    """Whole seconds until the window that contains `now` ends (at least 1)."""
    return max(1, math.ceil(window_start(now, window_seconds) + window_seconds - now))
