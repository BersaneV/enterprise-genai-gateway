"""ConversationStore on DynamoDB: partition key = conversation, sort key = time-ordered sequence."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

from genai_platform.domain.answers import Message


class DynamoConversationStore:
    def __init__(self, client: Any, table: str, ttl_days: int = 30) -> None:
        self._dynamo, self._table, self._ttl = client, table, ttl_days * 86_400

    def history(self, conversation_id: str, limit: int = 20) -> list[Message]:
        out = self._dynamo.query(
            TableName=self._table,
            KeyConditionExpression="conversation_id = :c",
            ExpressionAttributeValues={":c": {"S": conversation_id}},
            ScanIndexForward=False,
            Limit=limit,
        )
        items = reversed(out["Items"])
        return [
            Message(i["role"]["S"], i["content"]["S"], i.get("prompt", {}).get("S")) for i in items
        ]

    def append(self, conversation_id: str, messages: Sequence[Message]) -> None:
        now = time.time_ns()
        for offset, m in enumerate(messages):
            item = {
                "conversation_id": {"S": conversation_id},
                "seq": {"S": f"{now:020d}-{offset:04d}"},
                "role": {"S": m.role},
                "content": {"S": m.content},
                "expires_at": {"N": str(now // 1_000_000_000 + self._ttl)},
            }
            if m.prompt:
                item["prompt"] = {"S": m.prompt}
            self._dynamo.put_item(TableName=self._table, Item=item)
