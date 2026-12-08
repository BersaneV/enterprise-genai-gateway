"""KeywordSearchable contract: in-memory BM25 and Postgres full-text rank the passage that shares
the query's words first, return nothing without a shared word and stay inside one collection."""

from __future__ import annotations

import uuid

import pytest

from genai_platform.application.ports import KeywordSearchable
from genai_platform.domain.documents import Chunk, chunk_hash
from genai_platform.infrastructure.local.memory import InMemoryVectorIndex
from genai_platform.infrastructure.local.pgvector import PgVectorIndex

TEXTS = [
    "Backup snapshots are kept for 35 days in the backup vault.",
    "Page the incident commander and notify the privacy office within one hour.",
    "Mining cryptocurrency on company hardware is prohibited.",
]


def _chunks() -> list[Chunk]:
    vector = tuple([1.0] + [0.0] * 1023)
    return [Chunk("doc/a.md", chunk_hash(t, None), i, t, None, {"domain": "policies"}, vector)
            for i, t in enumerate(TEXTS)]  # fmt: skip


@pytest.fixture(params=["memory", "pgvector"])
def index(request: pytest.FixtureRequest) -> tuple[KeywordSearchable, str]:
    collection = f"c{uuid.uuid4().hex[:12]}"  # purged by tests/contract/conftest.py
    target = InMemoryVectorIndex() if request.param == "memory" else PgVectorIndex(request.getfixturevalue("database_url"))
    target.upsert(collection, _chunks())
    return target, collection


def test_matching_passage_ranks_first(index: tuple[KeywordSearchable, str]) -> None:
    target, collection = index
    hits = target.keyword_search(collection, "Who should we notify, the privacy office?", 3)
    assert hits and hits[0].text == TEXTS[1]
    assert hits[0].metadata["domain"] == "policies"
    assert all(h.score > 0 for h in hits)


def test_no_shared_word_no_hit_and_collections_isolated(index: tuple[KeywordSearchable, str]) -> None:
    target, collection = index
    assert target.keyword_search(collection, "Who painted the Mona Lisa?", 3) == []
    assert target.keyword_search(collection + "x", "privacy office", 3) == []
    assert target.keyword_search(collection, "the of and", 3) == []
