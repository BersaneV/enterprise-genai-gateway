"""ConversationStore on Postgres: one row per message, ordered by insertion."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from genai_platform.domain.answers import Message
from genai_platform.infrastructure.local.postgres import ConnectionPool


class PostgresConversationStore:
    def __init__(self, database_url: str) -> None:
        self._pool = ConnectionPool(database_url)

    def history(self, conversation_id: str, limit: int = 20) -> list[Message]:
        with self._pool.connection() as db:
            rows = db.run(
                "SELECT role, content, prompt FROM (SELECT id, role, content, prompt"
                " FROM conversation_messages WHERE conversation_id = :c ORDER BY id DESC"
                " LIMIT :n) last ORDER BY id",
                c=conversation_id,
                n=limit,
            )
        return [Message(role, content, prompt) for role, content, prompt in rows]

    def append(self, conversation_id: str, messages: Sequence[Message]) -> None:
        with self._pool.connection() as db:
            for m in messages:
                db.run(
                    "INSERT INTO conversation_messages (conversation_id, role, content, prompt)"
                    " VALUES (:c, :r, :t, :p)",
                    c=conversation_id,
                    r=m.role,
                    t=m.content,
                    p=m.prompt,
                )

    def purge(self, before: datetime) -> int:
        """Retention: delete messages older than the instant."""
        with self._pool.connection() as db:
            db.run("DELETE FROM conversation_messages WHERE created_at < :t", t=before)
            return int(db.row_count)
