"""Slice 1 follow-ups: composite parser in ENV=aws, CLI exit code, static media types."""

from __future__ import annotations

from typing import Any

import boto3
import pytest
from botocore.stub import ANY, Stubber
from doubles import CountingEmbedder, MemoryIndex, MemoryStore, NoEntities

from genai_platform.application.ingestion import IngestDocument, IngestWorker, SyncCorpus
from genai_platform.composition import ingestion as composition
from genai_platform.domain.chunking import semantic_chunks
from genai_platform.domain.documents import (
    DocumentMetadata,
    SourceDocument,
    UnsupportedFormatError,
    media_type,
)
from genai_platform.presentation.cli.ingestion import IngestionCommands, main

META = DocumentMetadata("Larkspur", "policies", "1")


def test_aws_composition_parses_text_locally_and_pdf_with_textract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, value in {
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "x",
        "AWS_SECRET_ACCESS_KEY": "x",
        "CORPUS_BUCKET": "corpus",
        "VECTOR_BUCKET": "vectors",
        "INGEST_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/ingest",
    }.items():
        monkeypatch.setenv(key, value)
    stubs: list[Stubber] = []
    real_client = boto3.client

    def client(service: str, *args: Any, **kwargs: Any) -> Any:
        made = real_client(service, *args, **kwargs)
        if service == "textract":
            stub = Stubber(made)
            stub.add_response(
                "analyze_document",
                {"Blocks": [{"Id": "1", "BlockType": "LINE", "Text": "Access review quarterly"}]},
                {"Document": {"Bytes": ANY}, "FeatureTypes": ["TABLES"]},
            )
            stub.activate()
            stubs.append(stub)
        return made

    monkeypatch.setattr(composition.boto3, "client", client)
    parser = composition.build("aws", composition.Path("data/corpus")).parser

    assert parser.parse(SourceDocument("s3/a.md", b"# Title\n\nBody text.", META)).startswith(
        "# Title"
    )
    assert parser.parse(SourceDocument("s3/t.csv", b"a,b\n1,2\n", META)) == "a: 1; b: 2"
    assert parser.parse(SourceDocument("s3/review.pdf", b"%PDF", META)) == (
        "Access review quarterly"
    )
    stubs[0].assert_no_pending_responses()  # Textract was called once, for the PDF only
    with pytest.raises(UnsupportedFormatError):
        parser.parse(SourceDocument("s3/talk.mp3", b"ID3", META))


class _Queue:
    def __init__(self) -> None:
        self.jobs: list[Any] = []

    def enqueue(self, payload: Any) -> str:
        from genai_platform.application.ports import Job

        self.jobs.append(Job(str(len(self.jobs)), payload, 1))
        return str(len(self.jobs))

    def claim(self) -> Any:
        return self.jobs.pop(0) if self.jobs else None

    def complete(self, job: Any) -> None:
        return None

    def fail(self, job: Any) -> None:
        self.jobs.append(job)


def test_cli_ingest_exits_non_zero_when_a_document_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, index, queue = MemoryStore(), MemoryIndex(), _Queue()
    store.add(SourceDocument("mem/ok.md", b"Audit logs are kept for one year online.", META))
    store.add(SourceDocument("mem/broken.bin", b"\x00\x01", META))

    class _Parser:
        def parse(self, doc: SourceDocument) -> str:
            if doc.uri.endswith(".bin"):
                raise UnsupportedFormatError(doc.uri)
            return doc.data.decode()

    ingest = IngestDocument(
        parser=_Parser(),
        extractor=NoEntities(),
        embedder=CountingEmbedder(),
        index=index,
        chunker=lambda text: semantic_chunks(text, max_chars=60),
        collection="c",
    )
    commands = IngestionCommands(
        syncs=[SyncCorpus(store=store, ingest=ingest, index=index, collection="c", queue=queue)],
        worker=IngestWorker(queue=queue, stores={"mem": store}, ingests=[ingest]),
        evaluations={},
        comparison=None,  # type: ignore[arg-type]  # ingest never compares embedders
        candidates={},
        baselines={},
        embedder_name="counting",
    )
    assert main(["ingest"], commands) == 1
    assert "mem/broken.bin" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("wiki/AC-7.md", "text/markdown"),
        ("files/a.CSV", "text/csv"),
        ("files/scan.pdf", "application/pdf"),
        ("files/talk.mp3", "audio/mpeg"),
        ("files/v1.2/no-extension", "application/octet-stream"),
        ("files/archive.tar.gz", "application/octet-stream"),
    ],
)
def test_media_type_comes_from_a_static_map(uri: str, expected: str) -> None:
    assert media_type(uri) == expected
    assert SourceDocument(uri, b"x", META).media_type == expected


def test_domain_does_not_import_mimetypes() -> None:
    import genai_platform.domain.documents as documents

    assert "mimetypes" not in documents.__dict__
