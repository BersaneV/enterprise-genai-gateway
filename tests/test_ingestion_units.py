"""Unit tests for ingestion logic the slice 1 oracle does not pin down."""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import partial
from pathlib import Path

import boto3
import pytest
from doctor import model_problems, read_lock
from doubles import CountingEmbedder, MemoryIndex, MemoryStore, NoEntities, TextParser
from moto import mock_aws

from genai_platform.application.evaluation import EvaluateRetrieval, GoldenCase
from genai_platform.application.ingestion import IngestDocument, IngestWorker, SyncCorpus
from genai_platform.application.ports import Job
from genai_platform.composition.ingestion import CachedParser, build
from genai_platform.domain.chunking import hierarchical_chunks, semantic_chunks
from genai_platform.domain.documents import (
    DocumentMetadata,
    InvalidDocumentError,
    SourceDocument,
    UnsupportedFormatError,
)
from genai_platform.domain.quality import assess, normalize
from genai_platform.infrastructure.aws.comprehend import MAX_BYTES, _segments
from genai_platform.infrastructure.aws.s3vectors import S3VectorsIndex
from genai_platform.infrastructure.aws.textract import TextractParser
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.filesystem import FilesystemDocumentStore
from genai_platform.infrastructure.local.parsers import LocalParser
from genai_platform.infrastructure.local.wiki import WikiConnector

META = DocumentMetadata(author="Ada", domain="security", version="2")
CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus"


def _doc(uri: str, text: str, meta: DocumentMetadata = META) -> SourceDocument:
    return SourceDocument(uri=uri, data=text.encode(), metadata=meta)


def test_filesystem_store_refuses_paths_outside_its_root(tmp_path: Path) -> None:
    (tmp_path / "root").mkdir()
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")
    store = FilesystemDocumentStore(tmp_path / "root", name="files")
    for uri in ["files/../secret.txt", "other/secret.txt", "files/missing.md"]:
        with pytest.raises(KeyError):
            store.get(uri)


def test_wiki_connector_reads_front_matter_and_links() -> None:
    wiki = WikiConnector(CORPUS / "wiki")
    assert len(wiki.list_uris()) == 20
    doc = wiki.get("wiki/AC-2.md")
    assert (doc.metadata.author, doc.metadata.domain) == ("NIST", "security-controls")
    assert "wiki/AC-3.md" in doc.metadata.extra["links"].split(", ")
    assert "author:" not in LocalParser().parse(doc), "front matter is metadata, not text"


def test_quality_rules_reject_bad_documents() -> None:
    empty_meta = DocumentMetadata(author="", domain="d", version="1")
    with pytest.raises(InvalidDocumentError, match="metadata"):
        assess(_doc("a.md", "x" * 50, empty_meta), "x" * 50)
    with pytest.raises(InvalidDocumentError, match="no text"):
        assess(_doc("a.md", ""), "")
    with pytest.raises(InvalidDocumentError, match="undecodable"):
        assess(_doc("a.md", ""), "ok ��")
    report = assess(_doc("a.md", ""), "short")
    assert report.warnings == ("shorter than 40 characters",)


def test_normalize_cleans_text() -> None:
    raw = "\uff23\uff4f\uff4e\uff54\uff52\uff4f\uff4c  AC-2\r\nsecu-\nrity\x07 review\n\n\n\nend  "
    assert normalize(raw) == "Control AC-2\nsecurity review\n\nend"


def test_regex_entities() -> None:
    text = "Call +1-555-0142 or dorian@larkspur.example; see AC-2(1) and https://x.example/a."
    kinds = {(e.kind, e.text) for e in RegexEntityExtractor().extract(text)}
    assert {
        ("PHONE", "+1-555-0142"),
        ("EMAIL", "dorian@larkspur.example"),
        ("CONTROL_ID", "AC-2(1)"),
    } <= kinds


def test_hierarchical_ingestion_stores_children_with_parent_context() -> None:
    index = MemoryIndex()
    ingest = IngestDocument(
        parser=TextParser(),
        extractor=RegexEntityExtractor(),
        embedder=CountingEmbedder(),
        index=index,
        chunker=partial(hierarchical_chunks, parent_size=300, child_size=60),
        collection="h",
    )
    text = "# AC-2 Accounts\n\n" + " ".join(f"Sentence {i} about accounts." for i in range(12))
    report = ingest.execute(_doc("mem/a.md", text))
    chunks = list(index.rows.values())
    assert report.chunks == len(chunks) > 1
    assert all(c.parent_text and c.text in c.parent_text for c in chunks)
    assert {c.metadata["author"] for c in chunks} == {"Ada"}
    assert any("CONTROL_ID:AC-2" in c.metadata["entities"] for c in chunks)


class _FlakyQueue:
    def __init__(self, jobs: list[Job]) -> None:
        self.jobs = jobs
        self.completed: list[str] = []
        self.failed: list[str] = []

    def enqueue(self, payload: Mapping[str, str]) -> str:
        return ""

    def claim(self) -> Job | None:
        return self.jobs.pop(0) if self.jobs else None

    def complete(self, job: Job) -> None:
        self.completed.append(job.id)

    def fail(self, job: Job) -> None:
        self.failed.append(job.id)


class _BrokenParser:
    def parse(self, doc: SourceDocument) -> str:
        if doc.uri.endswith(".bin"):
            raise UnsupportedFormatError(doc.uri)
        raise ConnectionError("model down")


def test_worker_retries_transient_errors_and_drops_permanent_ones() -> None:
    store = MemoryStore()
    for uri in ["mem/a.md", "mem/b.bin"]:
        store.add(_doc(uri, "text"))
    ingest = IngestDocument(
        parser=_BrokenParser(),
        extractor=NoEntities(),
        embedder=CountingEmbedder(),
        index=MemoryIndex(),
        chunker=partial(semantic_chunks, max_chars=50),
        collection="w",
    )
    queue = _FlakyQueue(
        [
            Job("1", {"store": "mem", "uri": "mem/a.md", "collection": "w"}, 1),
            Job("2", {"store": "mem", "uri": "mem/b.bin", "collection": "w"}, 1),
            Job("3", {"store": "mem", "uri": "mem/a.md", "collection": "w"}, 3),
        ]
    )
    waits: list[float] = []
    worker = IngestWorker(
        queue=queue,
        stores={"mem": store},
        ingests=[ingest],
        backoff_seconds=0.5,
        sleep=waits.append,
    )
    report = worker.run()["w"]
    assert queue.failed == ["1"], "transient error with attempts left goes back to the queue"
    assert waits == [0.5], "backoff before the retry, none for permanent errors or give-ups"
    assert queue.completed == ["2", "3"]
    assert set(report.failed) == {"mem/b.bin", "mem/a.md"}
    assert "gave up after 3 attempts" in report.failed["mem/a.md"]


def test_sync_with_a_queue_enqueues_instead_of_ingesting() -> None:
    store = MemoryStore()
    store.add(_doc("mem/a.md", "Some text that is long enough to be a document."))
    queue = _FlakyQueue([])
    sent: list[Mapping[str, str]] = []
    queue.enqueue = lambda payload: sent.append(payload) or ""  # type: ignore[method-assign,func-returns-value]
    index = MemoryIndex()
    ingest = IngestDocument(
        parser=TextParser(),
        extractor=NoEntities(),
        embedder=CountingEmbedder(),
        index=index,
        chunker=partial(semantic_chunks, max_chars=50),
        collection="q",
    )
    report = SyncCorpus(
        store=store, ingest=ingest, index=index, collection="q", queue=queue
    ).execute()
    assert report.queued == 1
    assert sent == [{"store": "mem", "uri": "mem/a.md", "collection": "q"}]
    assert index.rows == {}


def test_html_and_csv_become_markdown() -> None:
    parser = LocalParser()
    html = b"<h2>Rules</h2><ul><li>One</li><li>Two</li></ul><script>x()</script>"
    assert normalize(parser.parse(_doc("p.html", html.decode()))) == "## Rules\n\n- One\n- Two"
    csv_text = parser.parse(_doc("t.csv", "a,b\n1,2\n3,4\n"))
    assert csv_text == "a: 1; b: 2\n\na: 3; b: 4"


def test_textract_tables_become_markdown() -> None:
    blocks = [
        {"BlockType": "LINE", "Id": "l1", "Text": "Access review"},
        {
            "BlockType": "TABLE",
            "Id": "t",
            "Relationships": [{"Type": "CHILD", "Ids": ["c1", "c2", "c3", "c4"]}],
        },
        *[
            {
                "BlockType": "CELL",
                "Id": f"c{i}",
                "RowIndex": r,
                "ColumnIndex": c,
                "Relationships": [{"Type": "CHILD", "Ids": [f"w{i}"]}],
            }
            for i, (r, c) in enumerate([(1, 1), (1, 2), (2, 1), (2, 2)], start=1)
        ],
        *[
            {"BlockType": "WORD", "Id": f"w{i}", "Text": w}
            for i, w in enumerate(["Account", "Frequency", "Admin", "90d"], start=1)
        ],
    ]

    class _Client:
        def analyze_document(self, **_: object) -> dict[str, object]:
            return {"Blocks": blocks}

    text = TextractParser(_Client()).parse(_doc("scan.png", ""))
    assert text == "Access review\n\n| Account | Frequency |\n|---|---|\n| Admin | 90d |"


def test_comprehend_segments_respect_the_request_limit() -> None:
    text = "\n\n".join("x" * 40_000 for _ in range(4))
    segments = _segments(text)
    assert len(segments) == 2
    assert all(len(s.encode()) <= MAX_BYTES for s in segments)


def test_s3vectors_stores_text_and_metadata(aws_env: None) -> None:
    with mock_aws():
        client = boto3.client("s3vectors", region_name="us-east-1")
        client.create_vector_bucket(vectorBucketName="vectors")
        index = S3VectorsIndex(client, "vectors")
        embedder = CountingEmbedder()
        ingest = IngestDocument(
            parser=TextParser(),
            extractor=NoEntities(),
            embedder=embedder,
            index=index,
            chunker=partial(semantic_chunks, max_chars=80),
            collection="corpus",
        )
        ingest.execute(_doc("s3/a.md", "First paragraph about logging.\n\nSecond about backups."))
        vectors = client.list_vectors(
            vectorBucketName="vectors", indexName="corpus", returnMetadata=True
        )["vectors"]
    assert {v["metadata"]["text"] for v in vectors} == {
        "First paragraph about logging.",
        "Second about backups.",
    }
    assert {v["metadata"]["author"] for v in vectors} == {"Ada"}


def test_evaluate_retrieval_scores_ranks() -> None:
    index, embedder = MemoryIndex(), CountingEmbedder()
    ingest = IngestDocument(
        parser=TextParser(),
        extractor=NoEntities(),
        embedder=embedder,
        index=index,
        chunker=partial(semantic_chunks, max_chars=80),
        collection="e",
    )
    ingest.execute(_doc("mem/a.md", "Backups run nightly.\n\nLogs are kept for a year."))
    cases = [
        GoldenCase("how long are logs kept", "mem/a.md", "kept for a year"),
        GoldenCase("printer toner", "mem/z.md", "toner"),
    ]
    report = EvaluateRetrieval(embedder=embedder, index=index, collection="e").execute(cases, k=1)
    assert [r.rank for r in report.results] == [1, None]
    assert (report.hit_rate, report.mrr) == (0.5, 0.5)


def test_cached_parser_parses_each_version_once() -> None:
    calls: list[str] = []

    class _Parser:
        def parse(self, doc: SourceDocument) -> str:
            calls.append(doc.uri)
            return "text"

    cached = CachedParser(_Parser())
    for _ in range(3):
        cached.parse(_doc("a.md", "same"))
    assert calls == ["a.md"]


def test_unknown_env_is_rejected() -> None:
    with pytest.raises(ValueError, match="ENV must be"):
        build("prod", CORPUS)


def test_doctor_compares_pinned_digests() -> None:
    lock = read_lock("# comment\nqwen3.5:4b aaa\ngpt-oss:20b bbb\n")
    assert lock == {"qwen3.5:4b": "aaa", "gpt-oss:20b": "bbb"}
    assert model_problems({"qwen3.5:4b": "aaa", "gpt-oss:20b": "ccc"}, lock) == [
        "model gpt-oss:20b digest ccc != pinned bbb"
    ]
    assert model_problems({}, {"x": "1"}) == ["model x missing (run `make models`)"]


def test_corpus_metadata_is_complete() -> None:
    files = FilesystemDocumentStore(CORPUS / "files")
    for uri in files.list_uris():
        meta = json.loads((CORPUS / f"{uri}.meta.json").read_text(encoding="utf-8"))
        assert all(meta[k] for k in ("author", "domain", "version")), uri
