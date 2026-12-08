"""Deterministic in-memory doubles of the ingestion ports (part of the slice 1 oracle)."""

from __future__ import annotations

import math
import zlib
from collections.abc import Collection, Sequence

from genai_platform.domain.documents import Chunk, Entity, SearchHit, SourceDocument


class MemoryStore:
    def __init__(self, name: str = "mem") -> None:
        self.name = name
        self.docs: dict[str, SourceDocument] = {}

    def add(self, doc: SourceDocument) -> None:
        self.docs[doc.uri] = doc

    def list_uris(self) -> list[str]:
        return sorted(self.docs)

    def get(self, uri: str) -> SourceDocument:
        return self.docs[uri]


class TextParser:
    def parse(self, doc: SourceDocument) -> str:
        return doc.data.decode("utf-8")


class NoEntities:
    def extract(self, text: str) -> list[Entity]:
        return []


class CountingEmbedder:
    """Records every text it embeds; vectors are a cheap deterministic function of the text."""

    dimensions = 1024

    def __init__(self) -> None:
        self.texts: list[str] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.texts.extend(texts)
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimensions
            for token in text.lower().split():
                vector[zlib.crc32(token.encode()) % self.dimensions] += 1.0
            norm = math.sqrt(sum(v * v for v in vector)) or 1.0
            vectors.append([v / norm for v in vector])
        return vectors


class MemoryIndex:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str], Chunk] = {}

    def upsert(self, collection: str, chunks: Sequence[Chunk]) -> None:
        for chunk in chunks:
            assert len(chunk.vector) == CountingEmbedder.dimensions
            self.rows[(collection, chunk.doc_id, chunk.chunk_hash)] = chunk

    def chunk_hashes(self, collection: str, doc_id: str) -> set[str]:
        return {h for (c, d, h) in self.rows if c == collection and d == doc_id}

    def doc_ids(self, collection: str) -> set[str]:
        return {d for (c, d, _) in self.rows if c == collection}

    def delete(
        self, collection: str, doc_id: str, chunk_hashes: Collection[str] | None = None
    ) -> int:
        doomed = [
            key
            for key in self.rows
            if key[0] == collection
            and key[1] == doc_id
            and (chunk_hashes is None or key[2] in chunk_hashes)
        ]
        for key in doomed:
            del self.rows[key]
        return len(doomed)

    def search(self, collection: str, vector: Sequence[float], k: int) -> list[SearchHit]:
        scored = [
            (sum(a * b for a, b in zip(chunk.vector, vector, strict=True)), chunk)
            for (c, _, _), chunk in self.rows.items()
            if c == collection
        ]
        scored.sort(key=lambda pair: -pair[0])
        return [
            SearchHit(c.doc_id, c.text, c.parent_text, score, c.metadata) for score, c in scored[:k]
        ]

    def texts(self, collection: str, doc_id: str) -> set[str]:
        return {c.text for (col, d, _), c in self.rows.items() if col == collection and d == doc_id}
