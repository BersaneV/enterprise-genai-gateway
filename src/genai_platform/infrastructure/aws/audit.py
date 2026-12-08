"""AuditLog on DynamoDB: partition key = subject, sort key = time + random suffix (ordered)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from genai_platform.domain.governance import AuditEvent


class DynamoAuditLog:
    def __init__(self, client: Any, table: str) -> None:
        self._dynamo, self._table = client, table

    def record(self, event: AuditEvent) -> None:
        at = (event.at or datetime.now(UTC)).astimezone(UTC).isoformat()
        self._dynamo.put_item(
            TableName=self._table,
            Item={
                "subject": {"S": event.subject},
                "seq": {"S": f"{at}#{uuid.uuid4().hex[:8]}"},
                "kind": {"S": event.kind},
                "reason": {"S": event.reason},
                "detail": {"S": json.dumps(dict(event.detail))},
                "at": {"S": at},
            },
        )

    def find(self, subject: str) -> list[AuditEvent]:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "TableName": self._table,
            "KeyConditionExpression": "subject = :s",
            "ExpressionAttributeValues": {":s": {"S": subject}},
        }
        while True:
            out = self._dynamo.query(**kwargs)
            items += out["Items"]
            if "LastEvaluatedKey" not in out:
                break
            kwargs["ExclusiveStartKey"] = out["LastEvaluatedKey"]
        return [
            AuditEvent(
                i["kind"]["S"],
                i["subject"]["S"],
                i["reason"]["S"],
                json.loads(i["detail"]["S"]),
                datetime.fromisoformat(i["at"]["S"]),
            )
            for i in items
        ]

    def purge(self, before: datetime) -> int:
        """shortcut: scans the table; in production let a DynamoDB TTL attribute expire items."""
        purged, kwargs = (
            0,
            {
                "TableName": self._table,
                "FilterExpression": "#at < :t",
                "ExpressionAttributeNames": {"#at": "at"},
                "ExpressionAttributeValues": {":t": {"S": before.astimezone(UTC).isoformat()}},
                "ProjectionExpression": "subject, seq",
            },
        )
        while True:
            out = self._dynamo.scan(**kwargs)
            for item in out["Items"]:
                self._dynamo.delete_item(TableName=self._table, Key=item)
                purged += 1
            if "LastEvaluatedKey" not in out:
                return purged
            kwargs["ExclusiveStartKey"] = out["LastEvaluatedKey"]
