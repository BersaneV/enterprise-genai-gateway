"""Oracle (2): incremental sync embeds only what changed and forgets what was removed."""

from __future__ import annotations

from functools import partial

import pytest
from doubles import CountingEmbedder, MemoryIndex, MemoryStore, NoEntities, TextParser

from genai_platform.application.ingestion import IngestDocument, SyncCorpus
from genai_platform.domain.chunking import semantic_chunks
from genai_platform.domain.documents import DocumentMetadata, SourceDocument

CHUNKER = partial(semantic_chunks, max_chars=160)
META = DocumentMetadata(author="Oracle", domain="tests", version="1")
COLLECTION = "oracle"
TOPICS = ["backups", "logging", "passwords", "networks", "laptops", "vendors", "badges"]


def _text(topics: list[str]) -> str:
    return "\n\n".join(
        f"The {t} rule has its own paragraph. It says {t} are reviewed by the owner." for t in topics
    )


def _doc(uri: str, text: str) -> SourceDocument:
    return SourceDocument(uri=uri, data=text.encode("utf-8"), metadata=META)


def _chunk_texts(text: str) -> set[str]:
    return {span.text for span in CHUNKER(text)}


class World:
    def __init__(self) -> None:
        self.store = MemoryStore()
        self.embedder = CountingEmbedder()
        self.index = MemoryIndex()
        self.ingest = IngestDocument(
            parser=TextParser(),
            extractor=NoEntities(),
            embedder=self.embedder,
            index=self.index,
            chunker=CHUNKER,
            collection=COLLECTION,
        )
        self.sync = SyncCorpus(
            store=self.store, ingest=self.ingest, index=self.index, collection=COLLECTION
        )


@pytest.fixture
def world() -> World:
    w = World()
    w.store.add(_doc("mem/a.txt", _text(TOPICS[:4])))
    w.store.add(_doc("mem/b.txt", _text(TOPICS[3:])))
    return w


def test_first_sync_embeds_every_chunk(world: World) -> None:
    world.sync.execute()
    expected = _chunk_texts(_text(TOPICS[:4])) | _chunk_texts(_text(TOPICS[3:]))
    assert set(world.embedder.texts) == expected
    assert world.index.texts(COLLECTION, "mem/a.txt") == _chunk_texts(_text(TOPICS[:4]))


def test_identical_reingestion_embeds_nothing(world: World) -> None:
    world.sync.execute()
    world.embedder.texts.clear()
    report = world.sync.execute()
    assert world.embedder.texts == []
    assert all(r.embedded == 0 and r.deleted == 0 for r in report.ingested)


def test_changed_document_reprocesses_only_changed_chunks(world: World) -> None:
    world.sync.execute()
    old, new = _text(TOPICS[:4]), _text([*TOPICS[:1], "firewalls", *TOPICS[2:4], "printers"])
    world.store.add(_doc("mem/a.txt", new))
    world.embedder.texts.clear()
    report = world.ingest.execute(world.store.get("mem/a.txt"))
    changed = _chunk_texts(new) - _chunk_texts(old)
    assert changed and len(changed) < len(_chunk_texts(new))
    assert sorted(world.embedder.texts) == sorted(changed)
    assert report.embedded == len(changed)
    assert report.deleted == len(_chunk_texts(old) - _chunk_texts(new))
    assert world.index.texts(COLLECTION, "mem/a.txt") == _chunk_texts(new)


def test_removed_document_disappears_from_the_index(world: World) -> None:
    world.sync.execute()
    del world.store.docs["mem/b.txt"]
    world.embedder.texts.clear()
    report = world.sync.execute()
    assert report.removed == ["mem/b.txt"]
    assert world.index.doc_ids(COLLECTION) == {"mem/a.txt"}
    assert world.embedder.texts == []


def test_sync_only_removes_documents_of_its_own_store(world: World) -> None:
    world.sync.execute()
    other = MemoryStore(name="other")
    SyncCorpus(store=other, ingest=world.ingest, index=world.index, collection=COLLECTION).execute()
    assert world.index.doc_ids(COLLECTION) == {"mem/a.txt", "mem/b.txt"}
