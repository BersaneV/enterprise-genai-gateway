"""ConversationStore on Postgres: one row per message, ordered by insertion."""

from __future__ import annotations

from collections.abc import Sequence

import pg8000.native

from genai_platform.domain.answers import Message
from genai_platform.infrastructure.local.postgres import PerThreadConnection


class PostgresConversationStore:
    def __init__(self, database_url: str) -> None:
        self._conn = PerThreadConnection(database_url)

    @property
    def _db(self) -> pg8000.native.Connection:
        return self._conn.db

    def history(self, conversation_id: str, limit: int = 20) -> list[Message]:
        rows = self._db.run(
            "SELECT role, content, prompt FROM (SELECT id, role, content, prompt"
            " FROM conversation_messages WHERE conversation_id = :c ORDER BY id DESC LIMIT :n) last"
            " ORDER BY id",
            c=conversation_id,
            n=limit,
        )
        return [Message(role, content, prompt) for role, content, prompt in rows]

    def append(self, conversation_id: str, messages: Sequence[Message]) -> None:
        for m in messages:
            self._db.run(
                "INSERT INTO conversation_messages (conversation_id, role, content, prompt)"
                " VALUES (:c, :r, :t, :p)",
                c=conversation_id,
                r=m.role,
                t=m.content,
                p=m.prompt,
            )
