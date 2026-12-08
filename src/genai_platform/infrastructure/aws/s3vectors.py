"""VectorIndex on Amazon S3 Vectors: one index per collection, chunk text kept as metadata."""

from __future__ import annotations

import contextlib
from collections.abc import Collection, Sequence
from typing import Any

from genai_platform.domain.documents import Chunk, SearchHit

BATCH = 500
GET_BATCH = 100  # GetVectors accepts at most 100 keys


def _key(c: Chunk) -> str:
    return f"{c.doc_id}#{c.chunk_hash}"


def _meta(c: Chunk) -> dict[str, str]:
    return {
        **{k: v for k, v in c.metadata.items() if k not in RESERVED},
        "doc_id": c.doc_id,
        "chunk_hash": c.chunk_hash,
        "text": c.text,
        **({"parent_text": c.parent_text} if c.parent_text is not None else {}),
    }


RESERVED = {"doc_id", "chunk_hash", "text", "parent_text"}


class S3VectorsIndex:
    def __init__(self, client: Any, vector_bucket: str, dimensions: int = 1024) -> None:
        self._s3v, self._bucket, self._dims = client, vector_bucket, dimensions
        self._ready: set[str] = set()

    def _ensure(self, collection: str) -> None:
        if collection in self._ready:
            return
        with contextlib.suppress(self._s3v.exceptions.ConflictException):
            self._s3v.create_index(
                vectorBucketName=self._bucket,
                indexName=collection,
                dataType="float32",
                dimension=self._dims,
                distanceMetric="cosine",
                metadataConfiguration={"nonFilterableMetadataKeys": ["text", "parent_text"]},
            )
        self._ready.add(collection)

    def _keys(self, collection: str) -> list[str]:
        # shortcut: lists the whole index to find a document's chunks; fine for a demo corpus,
        # keep a doc -> keys manifest (S3 or DynamoDB) when the index grows past ~100k vectors.
        try:
            pages = self._s3v.get_paginator("list_vectors").paginate(
                vectorBucketName=self._bucket, indexName=collection
            )
            return [v["key"] for page in pages for v in page["vectors"]]
        except self._s3v.exceptions.NotFoundException:
            return []

    def upsert(self, collection: str, chunks: Sequence[Chunk]) -> None:
        self._ensure(collection)
        vectors = [
            {
                "key": _key(c),
                "data": {"float32": [float(v) for v in c.vector]},
                "metadata": _meta(c),
            }
            for c in chunks
        ]
        self._put(collection, vectors)

    def _put(self, collection: str, vectors: list[dict[str, Any]]) -> None:
        for start in range(0, len(vectors), BATCH):
            self._s3v.put_vectors(
                vectorBucketName=self._bucket,
                indexName=collection,
                vectors=vectors[start : start + BATCH],
            )

    def update_metadata(self, collection: str, chunks: Sequence[Chunk]) -> int:
        # S3 Vectors has no metadata-only update: read the stored vector back and put it again.
        wanted = {_key(c): _meta(c) for c in chunks}
        keys = list(wanted)
        stored = [
            v
            for start in range(0, len(keys), GET_BATCH)
            for v in self._s3v.get_vectors(
                vectorBucketName=self._bucket, indexName=collection,
                keys=keys[start : start + GET_BATCH], returnData=True, returnMetadata=True,
            )["vectors"]
        ]  # fmt: skip
        changed = [
            {"key": v["key"], "data": v["data"], "metadata": wanted[v["key"]]}
            for v in stored
            if v.get("metadata") != wanted[v["key"]]
        ]
        self._put(collection, changed)
        return len(changed)

    def chunk_hashes(self, collection: str, doc_id: str) -> set[str]:
        return {h for d, h in (k.rsplit("#", 1) for k in self._keys(collection)) if d == doc_id}

    def doc_ids(self, collection: str) -> set[str]:
        return {k.rsplit("#", 1)[0] for k in self._keys(collection)}

    def delete(
        self, collection: str, doc_id: str, chunk_hashes: Collection[str] | None = None
    ) -> int:
        doomed = [
            k
            for k in self._keys(collection)
            if k.rsplit("#", 1)[0] == doc_id
            and (chunk_hashes is None or k.rsplit("#", 1)[1] in chunk_hashes)
        ]
        for start in range(0, len(doomed), BATCH):
            self._s3v.delete_vectors(
                vectorBucketName=self._bucket,
                indexName=collection,
                keys=doomed[start : start + BATCH],
            )
        return len(doomed)

    def search(self, collection: str, vector: Sequence[float], k: int) -> list[SearchHit]:
        response = self._s3v.query_vectors(
            vectorBucketName=self._bucket,
            indexName=collection,
            topK=k,
            queryVector={"float32": [float(v) for v in vector]},
            returnMetadata=True,
            returnDistance=True,
        )
        hits = []
        for v in response["vectors"]:
            meta = v.get("metadata", {})
            hits.append(
                SearchHit(
                    doc_id=meta["doc_id"],
                    text=meta["text"],
                    parent_text=meta.get("parent_text"),
                    score=1 - float(v["distance"]),
                    metadata={key: str(val) for key, val in meta.items() if key not in RESERVED},
                )
            )
        return hits
