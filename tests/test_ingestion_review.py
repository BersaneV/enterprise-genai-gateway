"""Tests added after the slice 1 review: parser routing, audio, batching, embedder choice, metadata
refresh, the shared job queue, the CLI and the doctor's Colima check."""

from __future__ import annotations

import json
import string
import threading
import uuid
from collections.abc import Mapping, Sequence
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar

import boto3
import doctor
import pytest
from doubles import CountingEmbedder, MemoryIndex, MemoryStore, NoEntities, TextParser
from moto import mock_aws

from genai_platform.application.evaluation import (
    CompareEmbedders,
    EvaluateRetrieval,
    GoldenCase,
    choose_embedder,
)
from genai_platform.application.ingestion import IngestDocument, IngestWorker, SyncCorpus
from genai_platform.application.ports import Job
from genai_platform.domain.chunking import fixed_chunks, semantic_chunks
from genai_platform.domain.documents import Chunk, DocumentMetadata, SourceDocument
from genai_platform.infrastructure.aws.s3vectors import S3VectorsIndex
from genai_platform.infrastructure.local.embedders import HashingEmbedder, OllamaEmbedder
from genai_platform.infrastructure.local.memory import InMemoryVectorIndex
from genai_platform.infrastructure.local.parsers import LocalParser
from genai_platform.infrastructure.local.pgvector import PgVectorIndex
from genai_platform.presentation.cli.ingestion import IngestionCommands, main

CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus"
TEXT = "Backups run nightly and are kept for 35 days.\n\nAudit logs are kept for one year."


def _doc(uri: str, text: str, version: str = "1") -> SourceDocument:
    meta = DocumentMetadata(author="Ada", domain="security", version=version)
    return SourceDocument(uri=uri, data=text.encode(), metadata=meta)


def _ingest(index: object, embedder: object, collection: str = "c") -> IngestDocument:
    return IngestDocument(
        parser=TextParser(),
        extractor=NoEntities(),
        embedder=embedder,  # type: ignore[arg-type]
        index=index,  # type: ignore[arg-type]
        chunker=partial(semantic_chunks, max_chars=60),
        collection=collection,
    )


# 1. Parser routing and audio ---------------------------------------------------------------


class _RecordingConverter:
    def __init__(self) -> None:
        self.uris: list[str] = []

    def convert(self, doc: SourceDocument) -> str:
        self.uris.append(doc.uri)
        return f"transcript of {doc.uri}"


def test_audio_goes_to_the_converter_and_images_to_the_vision_model() -> None:
    converter, images = _RecordingConverter(), []

    def vision(image: bytes) -> str:
        images.append(image)
        return "text in the image"

    parser = LocalParser(vision=vision, converter=converter)
    assert parser.parse(_doc("files/brief.mp3", "ID3")) == "transcript of files/brief.mp3"
    assert parser.parse(_doc("files/call.WAV", "RIFF")) == "transcript of files/call.WAV"
    assert parser.parse(_doc("files/scan.png", "PNG")) == "text in the image"
    assert converter.uris == ["files/brief.mp3", "files/call.WAV"]
    assert images == [b"PNG"]


def test_docling_transcribes_the_corpus_mp3() -> None:
    pytest.importorskip("docling")
    from genai_platform.infrastructure.local.docling import DoclingConverter  # noqa: PLC0415

    path = CORPUS / "files" / "policies" / "security-awareness-briefing.mp3"
    doc = SourceDocument("files/policies/x.mp3", path.read_bytes(), DocumentMetadata("a", "d", "1"))
    text = LocalParser(converter=DoclingConverter()).parse(doc).lower()
    assert "lock your screen" in text
    assert "multi-factor" in text


# 2. Batching and embedder selection ---------------------------------------------------------


class _FakeOllama(BaseHTTPRequestHandler):
    batches: ClassVar[list[list[str]]] = []

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).batches.append(body["input"])
        vectors = [[float(len(t)), 1.0, 0.0] for t in body["input"]]
        payload = json.dumps({"embeddings": vectors}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return


def test_ollama_embedder_splits_input_into_batches() -> None:
    _FakeOllama.batches = []
    server = HTTPServer(("127.0.0.1", 0), _FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        embedder = OllamaEmbedder(
            f"http://127.0.0.1:{server.server_port}", "m", batch_size=2, dimensions=3
        )
        vectors = embedder.embed(["a", "bb", "ccc", "dddd", "eeeee"])
    finally:
        server.shutdown()
    assert _FakeOllama.batches == [["a", "bb"], ["ccc", "dddd"], ["eeeee"]]
    assert [round(v[0] / v[1], 3) for v in vectors] == [1, 2, 3, 4, 5], "order is preserved"


def test_ingestion_embeds_in_batches() -> None:
    calls: list[int] = []

    class _Embedder(CountingEmbedder):
        def embed(self, texts: Sequence[str]) -> list[list[float]]:
            calls.append(len(texts))
            return super().embed(texts)

    ingest = IngestDocument(
        parser=TextParser(),
        extractor=NoEntities(),
        embedder=_Embedder(),
        index=MemoryIndex(),
        chunker=partial(fixed_chunks, size=10),
        collection="b",
        batch_size=3,
    )
    report = ingest.execute(_doc("mem/a.md", (string.ascii_lowercase * 3)[:75]))
    assert report.embedded == 8
    assert calls == [3, 3, 2]


def test_compare_embedders_scores_each_candidate_on_a_fresh_index() -> None:
    store = MemoryStore()
    store.add(_doc("mem/a.md", TEXT))
    cases = [GoldenCase("how long are audit logs kept", "mem/a.md", "one year")]
    trials = CompareEmbedders(
        stores=[store],
        parser=TextParser(),
        extractor=NoEntities(),
        chunker=partial(semantic_chunks, max_chars=60),
        new_index=InMemoryVectorIndex,
    ).execute(
        {"counting": CountingEmbedder()}, cases, k=1, baselines={"hashing": HashingEmbedder()}
    )
    assert [(t.name, t.baseline) for t in trials] == [("counting", False), ("hashing", True)]
    assert all(t.dimensions == 1024 and t.report.hit_rate == 1 for t in trials)
    assert all(t.query_ms >= 0 and t.ingest_seconds >= 0 for t in trials)
    assert choose_embedder(trials).name == "counting", "a baseline is never chosen"


# 3. Metadata of unchanged chunks follows the new document version ---------------------------


class _UpdatableIndex(MemoryIndex):
    def update_metadata(self, collection: str, chunks: Sequence[Chunk]) -> int:
        changed = 0
        for c in chunks:
            key = (collection, c.doc_id, c.chunk_hash)
            if key in self.rows and self.rows[key].metadata != c.metadata:
                self.rows[key] = Chunk(**{**self.rows[key].__dict__, "metadata": c.metadata})
                changed += 1
        return changed


def test_new_version_refreshes_kept_chunks_without_reembedding() -> None:
    index, embedder = _UpdatableIndex(), CountingEmbedder()
    ingest = _ingest(index, embedder)
    ingest.execute(_doc("mem/a.md", TEXT, version="1"))
    embedder.texts.clear()
    report = ingest.execute(_doc("mem/a.md", TEXT + "\n\nNew rule.", version="2"))
    assert embedder.texts == ["New rule."]
    assert report.refreshed == 2
    assert {c.metadata["version"] for c in index.rows.values()} == {"2"}
    assert len({c.metadata["content_hash"] for c in index.rows.values()}) == 1
    assert ingest.execute(_doc("mem/a.md", TEXT + "\n\nNew rule.", version="2")).refreshed == 0


def _chunk(meta: Mapping[str, str]) -> Chunk:
    return Chunk("d", "h1", 0, "text", None, meta, tuple([1.0] + [0.0] * 1023))


def test_pgvector_updates_metadata_in_place(database_url: str) -> None:
    index, collection = PgVectorIndex(database_url), f"c{uuid.uuid4().hex[:12]}"
    index.upsert(collection, [_chunk({"version": "1"})])
    assert index.update_metadata(collection, [_chunk({"version": "2"})]) == 1
    assert index.update_metadata(collection, [_chunk({"version": "2"})]) == 0
    assert index.search(collection, _chunk({}).vector, 1)[0].metadata["version"] == "2"
    index.delete(collection, "d")


def test_s3vectors_updates_metadata_keeping_the_vector(aws_env: None) -> None:
    with mock_aws():
        client = boto3.client("s3vectors", region_name="us-east-1")
        client.create_vector_bucket(vectorBucketName="vectors")
        index = S3VectorsIndex(client, "vectors")
        index.upsert("col1", [_chunk({"version": "1"})])
        assert index.update_metadata("col1", [_chunk({"version": "2"})]) == 1
        assert index.update_metadata("col1", [_chunk({"version": "2"})]) == 0
        stored = client.get_vectors(
            vectorBucketName="vectors",
            indexName="col1",
            keys=["d#h1"],
            returnData=True,
            returnMetadata=True,
        )["vectors"][0]
    assert stored["metadata"]["version"] == "2"
    assert stored["data"]["float32"][0] == 1.0


# 4. One queue, several collections ----------------------------------------------------------


class _ListQueue:
    def __init__(self) -> None:
        self.jobs: list[Job] = []

    def enqueue(self, payload: Mapping[str, str]) -> str:
        self.jobs.append(Job(str(len(self.jobs)), dict(payload), 1))
        return self.jobs[-1].id

    def claim(self) -> Job | None:
        return self.jobs.pop(0) if self.jobs else None

    def complete(self, job: Job) -> None:
        return None

    def fail(self, job: Job) -> None:
        self.jobs.append(job)


def test_shared_queue_routes_each_job_to_its_collection() -> None:
    store, index, queue = MemoryStore(), MemoryIndex(), _ListQueue()
    store.add(_doc("mem/a.md", TEXT))
    small, large = (
        _ingest(index, CountingEmbedder(), "small"),
        IngestDocument(
            parser=TextParser(),
            extractor=NoEntities(),
            embedder=CountingEmbedder(),
            index=index,
            chunker=partial(fixed_chunks, size=500),
            collection="large",
        ),
    )
    for ingest in (small, large):
        SyncCorpus(
            store=store, ingest=ingest, index=index, collection=ingest.collection, queue=queue
        ).execute()
    assert [j.payload["collection"] for j in queue.jobs] == ["small", "large"]
    queue.enqueue({"store": "mem", "uri": "mem/a.md", "collection": "unknown"})
    reports = IngestWorker(queue=queue, stores={"mem": store}, ingests=[small, large]).run()
    assert len(index.texts("small", "mem/a.md")) == 2
    assert len(index.texts("large", "mem/a.md")) == 1
    assert [r.doc_id for r in reports["small"].ingested] == ["mem/a.md"]
    assert "KeyError" in reports["unknown"].failed["mem/a.md"]


# 7. CLI parses arguments and writes reports; the composition only wires --------------------


def _commands(store: MemoryStore, index: MemoryIndex) -> IngestionCommands:
    queue, embedder = _ListQueue(), CountingEmbedder()
    ingest = _ingest(index, embedder, "corpus")
    return IngestionCommands(
        syncs=[
            SyncCorpus(store=store, ingest=ingest, index=index, collection="corpus", queue=queue)
        ],
        worker=IngestWorker(queue=queue, stores={"mem": store}, ingests=[ingest]),
        evaluations={
            "corpus": EvaluateRetrieval(embedder=embedder, index=index, collection="corpus")
        },
        comparison=CompareEmbedders(
            stores=[store],
            parser=TextParser(),
            extractor=NoEntities(),
            chunker=partial(semantic_chunks, max_chars=60),
            new_index=InMemoryVectorIndex,
        ),
        candidates={"hashing": HashingEmbedder()},
        baselines={"counting": CountingEmbedder()},
        embedder_name="counting",
    )


def test_cli_ingest_then_eval_writes_the_reports(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store, index = MemoryStore(), MemoryIndex()
    store.add(_doc("mem/a.md", TEXT))
    commands = _commands(store, index)
    assert main(["ingest"], commands) == 0
    assert "documents=1 failed=0" in capsys.readouterr().out
    golden = tmp_path / "golden.json"
    golden.write_text(
        json.dumps([{"query": "audit logs kept", "uri": "mem/a.md", "expected": "one year"}]),
        encoding="utf-8",
    )
    assert main(["eval", str(golden), "--k", "2"], commands, reports_dir=tmp_path) == 0
    chosen = json.loads((tmp_path / "slice-01-embedders.json").read_text(encoding="utf-8"))
    assert chosen["chosen"] == "hashing"
    assert (tmp_path / "slice-01-retrieval.md").is_file()


def test_cli_rejects_a_malformed_golden_set(tmp_path: Path) -> None:
    golden = tmp_path / "golden.json"
    golden.write_text('[{"query": "only a query"}]', encoding="utf-8")
    with pytest.raises(ValueError, match="query, uri, expected"):
        main(["eval", str(golden)], _commands(MemoryStore(), MemoryIndex()), reports_dir=tmp_path)
    with pytest.raises(SystemExit):
        main(["unknown"], _commands(MemoryStore(), MemoryIndex()))


# 5. Doctor: no Colima is fine, a broken Colima is not ---------------------------------------


def test_doctor_skips_colima_when_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _: None)
    assert doctor.colima_free_gb() is None


def test_doctor_fails_when_colima_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _: "/usr/local/bin/colima")
    monkeypatch.setattr(doctor, "_run", lambda _: None)
    with pytest.raises(RuntimeError, match="Colima running"):
        doctor.colima_free_gb()
    df = "Filesystem 1K-blocks Used Available Use% Mounted\n/dev/vdb1 61 47 11534336 81% /x\n"
    monkeypatch.setattr(doctor, "_run", lambda _: df)
    assert doctor.colima_free_gb() == 11.0
