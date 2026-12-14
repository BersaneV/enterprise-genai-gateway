"""Contract of the AnswerCache port and of the corpus version of a VectorIndex, run against the
in-memory adapters and against Postgres + pgvector (real)."""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from genai_platform.application.caching import AnswerCaching
from genai_platform.domain.answers import Citation
from genai_platform.domain.cache import CachedAnswer, guard_terms
from genai_platform.domain.documents import Chunk
from genai_platform.domain.governance import LineageLink
from genai_platform.domain.guardrails import Finding
from genai_platform.infrastructure.local.answer_cache import InMemoryAnswerCache
from genai_platform.infrastructure.local.memory import InMemoryVectorIndex


@pytest.fixture(params=["memory", "pgvector"])
def cache(request: pytest.FixtureRequest) -> Iterator[Any]:
    if request.param == "memory":
        yield InMemoryAnswerCache()
        return
    url = request.getfixturevalue("database_url")
    from genai_platform.infrastructure.local.pg_answer_cache import PostgresAnswerCache
    from genai_platform.infrastructure.local.postgres import connect

    yield PostgresAnswerCache(url)
    db = connect(url)
    try:
        db.run("DELETE FROM answer_cache WHERE scope LIKE 'contract-%'")
    finally:
        db.close()


def scope() -> str:
    return f"contract-{uuid.uuid4().hex}"


def entry(text: str = "Every 90 days [1].", terms: tuple[str, ...] = ()) -> CachedAnswer:
    return CachedAnswer(
        answer_id="a1",
        text=text,
        citations=(Citation(1, "files/a.md", "Rotate.", "Rotate passwords.", 0.9, {"domain": "identity"}, True),),
        confidence=0.9,
        prompt="rag-answer@1.0.0",
        model="small",
        domains=("identity",),
        terms=terms,
        findings=(Finding("pii", "EMAIL", 0.8),),
        links=(LineageLink(1, "files/a.md", "1", "h1", "h2", "Rotate."),),
    )


class Fixed:
    """An embedder whose vectors have a chosen cosine with the first one."""

    dimensions = 3

    def __init__(self, cosines: dict[str, float]) -> None:
        self.cosines = cosines

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[self.cosines[t], math.sqrt(1 - self.cosines[t] ** 2), 0.0] for t in texts]


def test_an_entry_comes_back_whole_and_only_in_its_scope(cache: Any) -> None:
    mine, other = scope(), scope()
    assert cache.get(mine, "k") is None
    cache.put(mine, "k", [1.0, 0.0, 0.0], entry())
    assert cache.get(mine, "k") == entry()
    assert cache.get(mine, "other") is None
    assert cache.get(other, "k") is None
    assert cache.nearest(other, [1.0, 0.0, 0.0]) is None
    cache.put(mine, "k", None, entry("Replaced [1]."))
    assert cache.get(mine, "k") == entry("Replaced [1].")


def test_nearest_is_the_most_similar_entry_with_a_vector(cache: Any) -> None:
    mine = scope()
    assert cache.nearest(mine, [1.0, 0.0, 0.0]) is None
    cache.put(mine, "no-vector", None, entry("none"))
    cache.put(mine, "far", [0.0, 1.0, 0.0], entry("far"))
    cache.put(mine, "near", [0.8, 0.6, 0.0], entry("near"))
    found, similarity = cache.nearest(mine, [1.0, 0.0, 0.0])
    assert found == entry("near") and abs(similarity - 0.8) < 1e-6


def test_purge_drops_old_entries(cache: Any) -> None:
    mine = scope()
    cache.put(mine, "k", None, entry())
    assert cache.purge(datetime.now(UTC) - timedelta(days=1)) == 0
    assert cache.get(mine, "k") == entry()
    assert cache.purge(datetime.now(UTC) + timedelta(days=1)) >= 1
    assert cache.get(mine, "k") is None


def test_a_paraphrase_hits_and_a_different_question_does_not(cache: Any) -> None:
    embedder = Fixed({"how often?": 1.0, "how frequently?": 0.96, "who approves?": 0.5})
    caching = AnswerCaching(cache, embedder=embedder, threshold=0.95)
    mine = scope()
    caching.save(mine, "how often?", entry(terms=guard_terms("how often?")))
    found = caching.lookup(mine, "how frequently?")
    assert found is not None
    answer, hit = found
    assert answer.text == entry().text and hit.kind == "semantic" and abs(hit.similarity - 0.96) < 1e-6  # fmt: skip
    assert caching.lookup(mine, "who approves?") is None
    exact = caching.lookup(mine, "How  often?")
    assert exact is not None and exact[1].kind == "exact"
    assert AnswerCaching(cache, embedder=embedder, threshold=0.97).lookup(mine, "how frequently?") is None  # fmt: skip


def chunk(doc: str, text: str) -> Chunk:
    return Chunk(doc, f"h-{text}", 0, text, None, {"domain": "identity"}, (1.0,) + (0.0,) * 1023)


@pytest.mark.parametrize("kind", ["memory", "pgvector"])
def test_the_corpus_version_changes_with_every_write_and_only_then(kind: str, request: pytest.FixtureRequest) -> None:  # fmt: skip
    if kind == "memory":
        index: Any = InMemoryVectorIndex()
    else:
        from genai_platform.infrastructure.local.pgvector import PgVectorIndex

        index = PgVectorIndex(request.getfixturevalue("database_url"))
    collection = f"c{uuid.uuid4().hex[:12]}"
    start = index.version(collection)
    assert start and index.version(collection) == start
    index.upsert(collection, [chunk("d", "one")])
    added = index.version(collection)
    assert added != start
    index.search(collection, [1.0] + [0.0] * 1023, 1)
    assert index.version(collection) == added
    index.delete(collection, "d")
    assert index.version(collection) not in (start, added)
