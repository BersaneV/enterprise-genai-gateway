"""AnswerCache in memory (tests, single process); the Postgres adapter is the persisted one."""

from __future__ import annotations

import math
import threading
from collections.abc import Sequence
from datetime import UTC, datetime

from genai_platform.domain.cache import CachedAnswer


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    norms = math.hypot(*a) * math.hypot(*b)
    return sum(x * y for x, y in zip(a, b, strict=True)) / norms if norms else 0.0


class InMemoryAnswerCache:
    # shortcut: grows until purged and is lost on restart.
    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], tuple[list[float] | None, CachedAnswer, datetime]] = {}
        self._lock = threading.Lock()

    def get(self, scope: str, key: str) -> CachedAnswer | None:
        with self._lock:
            row = self._rows.get((scope, key))
        return row[1] if row else None

    def nearest(self, scope: str, vector: Sequence[float]) -> tuple[CachedAnswer, float] | None:
        with self._lock:
            scored = [
                (entry, _cosine(stored, vector))
                for (held, _), (stored, entry, _at) in self._rows.items()
                if held == scope and stored is not None
            ]
        return max(scored, key=lambda pair: pair[1], default=None)

    def put(
        self, scope: str, key: str, vector: Sequence[float] | None, entry: CachedAnswer
    ) -> None:
        stored = None if vector is None else list(vector)
        with self._lock:
            self._rows[(scope, key)] = (stored, entry, datetime.now(UTC))

    def purge(self, before: datetime) -> int:
        with self._lock:
            old = [key for key, (_, _, at) in self._rows.items() if at < before]
            for key in old:
                del self._rows[key]
        return len(old)
