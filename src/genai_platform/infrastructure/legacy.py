"""TicketSystem over the legacy system's REST API (stdlib only).

The legacy system is slow and flaky, so every create carries an Idempotency-Key and is retried with
exponential backoff on timeouts, connection errors, 429 and 5xx; other 4xx answers are final. A
retry after a timeout can therefore never create a second ticket. When the attempts run out the
error says how many were made and why the last one failed.
"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from genai_platform.application.ports import LegacyError, LegacyTimeoutError
from genai_platform.domain.agents import Ticket, TicketDraft

RETRYABLE = {429, 500, 502, 503, 504}


class LegacyTicketClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 5.0,
        attempts: int = 3,
        backoff: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError(f"legacy URL must be http(s): {base_url!r}")
        self._url, self._timeout, self._attempts = base_url.rstrip("/"), timeout, attempts
        self._backoff, self._sleep = backoff, sleep

    def create(self, draft: TicketDraft, idempotency_key: str) -> Ticket:
        body = json.dumps(
            {"title": draft.title, "description": draft.description, "severity": draft.severity}
        ).encode()
        failure, timed_out = "", False
        for attempt in range(1, self._attempts + 1):
            request = urllib.request.Request(  # noqa: S310 - scheme checked in __init__
                f"{self._url}/tickets",
                data=body,
                headers={"Content-Type": "application/json", "Idempotency-Key": idempotency_key},
            )
            try:
                with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                    data = json.load(response)
                return Ticket(
                    str(data["id"]), str(data["title"]), str(data.get("description", "")),
                    str(data["severity"]), str(data["status"]),
                )  # fmt: skip
            except urllib.error.HTTPError as error:
                if error.code not in RETRYABLE:
                    raise LegacyError(
                        f"legacy system rejected the request: HTTP {error.code}"
                    ) from error
                failure, timed_out = f"HTTP {error.code}", False
            except TimeoutError:
                failure, timed_out = f"timed out after {self._timeout}s", True
            except urllib.error.URLError as error:
                timed_out = isinstance(error.reason, TimeoutError | socket.timeout)
                failure = f"timed out after {self._timeout}s" if timed_out else str(error.reason)
            if attempt < self._attempts:
                self._sleep(self._backoff * 2 ** (attempt - 1))
        message = f"legacy system unavailable after {self._attempts} attempts: {failure}"
        raise (LegacyTimeoutError if timed_out else LegacyError)(message)
