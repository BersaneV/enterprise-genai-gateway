"""Oracle (4) VectorIndex: pgvector and S3 Vectors keep the same incremental-sync bookkeeping."""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterator

import boto3
import pytest
from botocore.stub import ANY, Stubber
from moto import mock_aws

from genai_platform.application.ports import VectorIndex
from genai_platform.domain.documents import Chunk
from genai_platform.infrastructure.aws.s3vectors import S3VectorsIndex
from genai_platform.infrastructure.local.pgvector import PgVectorIndex

DIMS = 1024


def _vector(i: int) -> tuple[float, ...]:
    v = [0.0] * DIMS
    v[i] = 1.0
    return tuple(v)


def _chunk(doc: str, h: str, i: int, parent: str | None = None) -> Chunk:
    return Chunk(doc_id=doc, chunk_hash=h, ordinal=i, text=f"text {doc} {h}", parent_text=parent,
                 metadata={"author": "Ada", "domain": "security"}, vector=_vector(i))  # fmt: skip


@pytest.fixture(params=["pgvector", "s3vectors"])
def index(request: pytest.FixtureRequest, aws_env: None) -> Iterator[VectorIndex]:
    if request.param == "pgvector":
        yield PgVectorIndex(request.getfixturevalue("database_url"))
    else:
        with mock_aws():
            client = boto3.client("s3vectors", region_name="us-east-1")
            client.create_vector_bucket(vectorBucketName="vectors")
            yield S3VectorsIndex(client, vector_bucket="vectors")


@pytest.fixture
def collection() -> str:
    return f"c{uuid.uuid4().hex[:12]}"


def test_upsert_then_bookkeeping(index: VectorIndex, collection: str) -> None:
    index.upsert(collection, [_chunk("a", "h1", 1), _chunk("a", "h2", 2), _chunk("b", "h3", 3)])
    assert index.chunk_hashes(collection, "a") == {"h1", "h2"}
    assert index.doc_ids(collection) == {"a", "b"}
    assert index.chunk_hashes(collection, "missing") == set()


def test_upsert_is_idempotent(index: VectorIndex, collection: str) -> None:
    index.upsert(collection, [_chunk("a", "h1", 1)])
    index.upsert(collection, [_chunk("a", "h1", 1)])
    assert index.chunk_hashes(collection, "a") == {"h1"}


def test_delete_some_chunks_then_the_document(index: VectorIndex, collection: str) -> None:
    index.upsert(collection, [_chunk("a", "h1", 1), _chunk("a", "h2", 2), _chunk("b", "h3", 3)])
    assert index.delete(collection, "a", {"h1"}) == 1
    assert index.chunk_hashes(collection, "a") == {"h2"}
    assert index.delete(collection, "a") == 1
    assert index.doc_ids(collection) == {"b"}


def test_collections_are_isolated(index: VectorIndex, collection: str) -> None:
    index.upsert(collection, [_chunk("a", "h1", 1)])
    index.upsert(collection + "x", [_chunk("z", "h9", 9)])
    assert index.doc_ids(collection) == {"a"}


def test_pgvector_search_ranks_by_similarity(database_url: str, collection: str) -> None:
    index = PgVectorIndex(database_url)
    index.upsert(collection, [_chunk("a", "h1", 1, parent="parent a"), _chunk("b", "h2", 2)])
    query = [0.0] * DIMS
    query[1], query[2] = 0.9, math.sqrt(1 - 0.81)
    hits = index.search(collection, query, 2)
    assert [h.doc_id for h in hits] == ["a", "b"]
    assert hits[0].text == "text a h1" and hits[0].parent_text == "parent a"
    assert hits[0].metadata["author"] == "Ada"
    assert hits[0].score > hits[1].score


def test_s3vectors_search_maps_the_query_response() -> None:
    client = boto3.client("s3vectors", region_name="us-east-1", aws_access_key_id="x",
                          aws_secret_access_key="x")  # fmt: skip
    with Stubber(client) as stub:
        stub.add_response(
            "query_vectors",
            {"vectors": [{"key": "a#h1", "distance": 0.1, "metadata": {
                "doc_id": "a", "text": "text a", "parent_text": "parent a", "author": "Ada"}}],
             "distanceMetric": "cosine"},
            {"vectorBucketName": "vectors", "indexName": "col1", "topK": 1,
             "queryVector": {"float32": ANY}, "returnMetadata": True, "returnDistance": True},
        )  # fmt: skip
        hits = S3VectorsIndex(client, vector_bucket="vectors").search("col1", list(_vector(1)), 1)
    assert hits[0].doc_id == "a" and hits[0].parent_text == "parent a"
    assert math.isclose(hits[0].score, 0.9)
