"""EventPublisher on Amazon EventBridge (put_events). Tested with botocore Stubber."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

SOURCE = "enterprise-genai-gateway"


class EventPublishError(RuntimeError):
    pass


class EventBridgePublisher:
    def __init__(self, client: Any, bus_name: str, source: str = SOURCE) -> None:
        self._events, self._bus, self._source = client, bus_name, source

    def publish(self, event_type: str, detail: Mapping[str, Any]) -> None:
        out = self._events.put_events(
            Entries=[
                {
                    "Source": self._source,
                    "DetailType": event_type,
                    "Detail": json.dumps(detail, sort_keys=True),
                    "EventBusName": self._bus,
                }
            ]
        )
        if out.get("FailedEntryCount"):
            failed = out["Entries"][0]
            raise EventPublishError(f"{failed.get('ErrorCode')}: {failed.get('ErrorMessage')}")
