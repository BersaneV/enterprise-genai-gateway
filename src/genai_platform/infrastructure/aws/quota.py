"""QuotaStore on DynamoDB: one item per (key, window), incremented atomically with ADD, so every
API replica counts into the same window. The table: partition key `pk` (S), TTL `expires_at`."""

from __future__ import annotations

from typing import Any

from genai_platform.domain.quota import window_start

KEEP_AFTER_WINDOW_SECONDS = (
    3600  # a finished window is only kept this long, then DynamoDB expires it
)


class DynamoQuotaStore:
    def __init__(self, client: Any, table: str) -> None:
        self._dynamo, self._table = client, table

    @staticmethod
    def _pk(key: str, window_seconds: int, start: int) -> str:
        return f"{key}#{window_seconds}#{start}"

    def add(self, key: str, amount: int, *, window_seconds: int, now: float) -> int:
        start = window_start(now, window_seconds)
        out = self._dynamo.update_item(
            TableName=self._table,
            Key={"pk": {"S": self._pk(key, window_seconds, start)}},
            UpdateExpression="ADD #total :a SET #expires = :e",
            ExpressionAttributeNames={"#total": "total", "#expires": "expires_at"},
            ExpressionAttributeValues={
                ":a": {"N": str(amount)},
                ":e": {"N": str(start + window_seconds + KEEP_AFTER_WINDOW_SECONDS)},
            },
            ReturnValues="UPDATED_NEW",
        )
        return int(out["Attributes"]["total"]["N"])

    def used(self, key: str, *, window_seconds: int, now: float) -> int:
        start = window_start(now, window_seconds)
        out = self._dynamo.get_item(
            TableName=self._table,
            Key={"pk": {"S": self._pk(key, window_seconds, start)}},
            ConsistentRead=True,
        )
        return int(out.get("Item", {}).get("total", {}).get("N", 0))
