"""In-memory VectorIndex (brute-force cosine) for evals that compare embedders of any size."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from genai_platform.domain.documents import Chunk, SearchHit


class InMemoryVectorIndex:
    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], Chunk] = {}

    def upsert(self, collection: str, chunks: Sequence[Chunk]) -> None:
        self._rows.update({(collection, c.doc_id, c.chunk_hash): c for c in chunks})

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
