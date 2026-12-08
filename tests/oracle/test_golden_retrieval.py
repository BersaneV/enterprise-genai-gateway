"""Oracle (3): the 15 golden queries find the expected passage in the top 5 (deterministic embedder)."""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path

import pytest
from doubles import MemoryIndex

from genai_platform.application.ingestion import IngestDocument
from genai_platform.domain.chunking import semantic_chunks
from genai_platform.infrastructure.local.embedders import HashingEmbedder
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.filesystem import FilesystemDocumentStore
from genai_platform.infrastructure.local.parsers import LocalParser
from genai_platform.infrastructure.local.wiki import WikiConnector

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "data" / "corpus"
GOLDEN = json.loads((ROOT / "evals" / "golden" / "slice-01.json").read_text(encoding="utf-8"))
TEXT_FORMATS = {".md", ".html", ".csv"}  # binary formats need Docling or a vision model (eval-local)
COLLECTION = "golden"

embedder = HashingEmbedder()
index = MemoryIndex()


@pytest.fixture(scope="module", autouse=True)
def _ingest_corpus() -> None:
    ingest = IngestDocument(
        parser=LocalParser(),
        extractor=RegexEntityExtractor(),
        embedder=embedder,
        index=index,
        chunker=partial(semantic_chunks, max_chars=800),
        collection=COLLECTION,
    )
    stores = [FilesystemDocumentStore(CORPUS / "files", name="files"), WikiConnector(CORPUS / "wiki")]
    for store in stores:
        for uri in store.list_uris():
            if Path(uri).suffix in TEXT_FORMATS:
                ingest.execute(store.get(uri))


def test_golden_set_has_15_queries() -> None:
    assert len(GOLDEN) == 15


@pytest.mark.parametrize("case", GOLDEN, ids=[c["uri"] + ":" + c["expected"][:20] for c in GOLDEN])
def test_golden_query_hits_top5(case: dict[str, str]) -> None:
    hits = index.search(COLLECTION, embedder.embed([case["query"]])[0], 5)
    assert any(h.doc_id == case["uri"] and case["expected"] in h.text for h in hits), [
        (h.doc_id, h.text[:60]) for h in hits
    ]
