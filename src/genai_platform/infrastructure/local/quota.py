"""QuotaStore in memory: fixed-window counters; windows that ended are dropped as new ones start."""

from __future__ import annotations

import threading

from genai_platform.domain.quota import window_start


class InMemoryQuotaStore:
    """shortcut: per process, so with N API replicas a user gets N times the limit; the DynamoDB
    adapter (atomic ADD) is the shared one for more than one replica."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, int, int], int] = {}
        self._lock = threading.Lock()

    def add(self, key: str, amount: int, *, window_seconds: int, now: float) -> int:
        slot = (key, window_seconds, window_start(now, window_seconds))
        with self._lock:
            for old in [k for k in self._counts if k[:2] == slot[:2] and k[2] < slot[2]]:
                del self._counts[old]  # that window is over
            self._counts[slot] = self._counts.get(slot, 0) + amount
            return self._counts[slot]

    def used(self, key: str, *, window_seconds: int, now: float) -> int:
        with self._lock:
            return self._counts.get((key, window_seconds, window_start(now, window_seconds)), 0)
