"""In-memory adapters: a VectorIndex (brute-force cosine + BM25 keyword search) for evals and
tests, and a ConversationStore for single-process runs."""

from __future__ import annotations

import math
import threading
import uuid
from collections import Counter, defaultdict
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import UTC, datetime

from genai_platform.domain.answers import Message, content_words
from genai_platform.domain.documents import Chunk, SearchHit
from genai_platform.domain.governance import AuditEvent


class InMemoryVectorIndex:
    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], Chunk] = {}
        self._born, self._writes = uuid.uuid4().hex, 0  # never the version of another instance

    def upsert(self, collection: str, chunks: Sequence[Chunk]) -> None:
        self._rows.update({(collection, c.doc_id, c.chunk_hash): c for c in chunks})
        self._writes += 1

    def version(self, collection: str) -> str:
        return f"{self._born}:{self._writes}"

    def chunk_hashes(self, collection: str, doc_id: str) -> set[str]:
        return {h for c, d, h in self._rows if c == collection and d == doc_id}

    def doc_ids(self, collection: str) -> set[str]:
        return {d for c, d, _ in self._rows if c == collection}

    def delete(
        self, collection: str, doc_id: str, chunk_hashes: Collection[str] | None = None
    ) -> int:
        doomed = [
            k
            for k in self._rows
            if k[:2] == (collection, doc_id) and (chunk_hashes is None or k[2] in chunk_hashes)
        ]
        for k in doomed:
            del self._rows[k]
        self._writes += 1
        return len(doomed)

    def search(self, collection: str, vector: Sequence[float], k: int) -> list[SearchHit]:
        scored = sorted(
            (
                (sum(a * b for a, b in zip(c.vector, vector, strict=True)), c)
                for (col, _, _), c in self._rows.items()
                if col == collection
            ),
            key=lambda pair: -pair[0],
        )
        return [SearchHit(c.doc_id, c.text, c.parent_text, s, c.metadata) for s, c in scored[:k]]

    def keyword_search(self, collection: str, query: str, k: int) -> list[SearchHit]:
        """Okapi BM25 (k1=1.2, b=0.75) over the passage text; passages with no term are left out."""
        chunks = [c for (col, _, _), c in self._rows.items() if col == collection]
        terms = set(content_words(query))
        if not chunks or not terms:
            return []
        bags = [Counter(content_words(c.text)) for c in chunks]
        avg = sum(sum(b.values()) for b in bags) / len(bags) or 1.0
        df = Counter(t for b in bags for t in terms if t in b)
        scored = []
        for chunk, bag in zip(chunks, bags, strict=True):
            length = sum(bag.values())
            score = sum(
                math.log(1 + (len(bags) - df[t] + 0.5) / (df[t] + 0.5))
                * bag[t]
                * 2.2
                / (bag[t] + 1.2 * (0.25 + 0.75 * length / avg))
                for t in terms
                if t in bag
            )
            if score > 0:
                scored.append((score, chunk))
        scored.sort(key=lambda pair: -pair[0])
        return [SearchHit(c.doc_id, c.text, c.parent_text, s, c.metadata) for s, c in scored[:k]]


class InMemoryConversationStore:
    # shortcut: lost on restart and not shared between processes; Postgres/DynamoDB adapters are.
    def __init__(self) -> None:
        self._messages: dict[str, list[Message]] = defaultdict(list)

    def history(self, conversation_id: str, limit: int = 20) -> list[Message]:
        return self._messages.get(conversation_id, [])[-limit:]

    def append(self, conversation_id: str, messages: Sequence[Message]) -> None:
        self._messages[conversation_id].extend(messages)


class InMemoryAuditLog:
    """AuditLog for tests and single-process runs; a lock makes it safe for the API's threads."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []
        self._lock = threading.Lock()

    def record(self, event: AuditEvent) -> None:
        with self._lock:
            self._events.append(replace(event, at=event.at or datetime.now(UTC)))

    def find(self, subject: str) -> list[AuditEvent]:
        with self._lock:
            return [e for e in self._events if e.subject == subject]

    def purge(self, before: datetime) -> int:
        with self._lock:
            kept = [e for e in self._events if e.at is None or e.at >= before]
            purged, self._events = len(self._events) - len(kept), kept
        return purged
