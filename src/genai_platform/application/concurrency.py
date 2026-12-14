"""A bound on the answers being worked on at once: slots are taken atomically and never queued, so
the excess is refused with a clear error instead of piling up in front of the models.

shortcut: per process, like the in-memory quota; with several API replicas each has its own bound.
"""

from __future__ import annotations

import threading

from genai_platform.application.ports import ConcurrencyLimitError


class ConcurrencyLimit:
    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("the concurrency limit must be at least 1")
        self.limit, self._taken, self._lock = limit, 0, threading.Lock()

    def take(self, wanted: int = 1) -> int:
        """Take up to `wanted` of the free slots (a batch runs as parallel as they allow) and
        return how many; raise ConcurrencyLimitError when none is free."""
        with self._lock:
            got = min(wanted, self.limit - self._taken)
            self._taken += got
        if got < 1:
            raise ConcurrencyLimitError(
                f"too many concurrent answers (limit {self.limit}); retry shortly",
                retry_after=1,
                kind="concurrency",
            )
        return got

    def give(self, slots: int) -> None:
        with self._lock:
            self._taken -= slots
