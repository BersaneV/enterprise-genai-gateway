"""The API serves requests from a thread pool: the Postgres adapters must be safe to share."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

from genai_platform.domain.answers import Message
from genai_platform.infrastructure.local.conversations import PostgresConversationStore
from genai_platform.infrastructure.local.pgvector import PgVectorIndex
from genai_platform.infrastructure.local.postgres import connect

THREADS, ROUNDS = 8, 15


def test_adapters_shared_by_8_threads(database_url: str) -> None:
    store, index = PostgresConversationStore(database_url), PgVectorIndex(database_url)
    conversation = f"contract-{uuid.uuid4().hex}"  # deleted at the end
    store.append(conversation, [Message("user", "q"), Message("assistant", "a")])
    vector = [1.0] + [0.0] * 1023

    def work(n: int) -> int:
        done = 0
        for _ in range(ROUNDS):
            assert len(store.history(conversation)) >= 2
            index.search("corpus-hierarchical", vector, 3)
            index.keyword_search("corpus-hierarchical", "privacy office", 3)
            store.append(conversation, [Message("user", f"thread {n}")])
            done += 1
        return done

    try:
        with ThreadPoolExecutor(THREADS) as pool:
            results = list(pool.map(work, range(THREADS)))
        assert results == [ROUNDS] * THREADS
        assert len(store.history(conversation, limit=1000)) == 2 + THREADS * ROUNDS
    finally:
        db = connect(database_url)
        db.run("DELETE FROM conversation_messages WHERE conversation_id = :c", c=conversation)
        db.close()
