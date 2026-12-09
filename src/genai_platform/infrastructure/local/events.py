"""EventPublisher for a single process: keeps the events in memory (tests, local demo).

shortcut: lost on restart and invisible to other processes; the AWS adapter uses EventBridge.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import Any


class InMemoryEventPublisher:
    def __init__(self) -> None:
        self.events: list[tuple[str, Mapping[str, Any]]] = []
        self._lock = threading.Lock()

    def publish(self, event_type: str, detail: Mapping[str, Any]) -> None:
        with self._lock:
            self.events.append((event_type, dict(detail)))
