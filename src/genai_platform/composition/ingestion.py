"""Composition root for ingestion: ENV=local (default) or ENV=aws picks the adapters.

It only builds dependencies; argument parsing and reports live in presentation/cli/ingestion.py.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath

import boto3

from genai_platform.application.evaluation import CompareEmbedders, EvaluateRetrieval
from genai_platform.application.ingestion import Chunker, IngestDocument, IngestWorker, SyncCorpus
from genai_platform.application.ports import (
    AuditLog,
    DocumentStore,
    Embedder,
    EntityExtractor,
    GuardrailEngine,
    JobQueue,
    Parser,
    VectorIndex,
)
from genai_platform.domain.chunking import fixed_chunks, hierarchical_chunks, semantic_chunks
from genai_platform.domain.documents import SourceDocument
from genai_platform.infrastructure.aws.comprehend import ComprehendEntityExtractor
from genai_platform.infrastructure.aws.s3 import S3DocumentStore
from genai_platform.infrastructure.aws.s3vectors import S3VectorsIndex
from genai_platform.infrastructure.aws.sqs import SqsJobQueue
from genai_platform.infrastructure.aws.textract import SUPPORTED as TEXTRACT_FORMATS
from genai_platform.infrastructure.aws.textract import TextractParser
from genai_platform.infrastructure.aws.titan import MODEL_ID, TitanEmbedder
from genai_platform.infrastructure.local.embedders import HashingEmbedder, OllamaEmbedder
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.filesystem import FilesystemDocumentStore
from genai_platform.infrastructure.local.memory import InMemoryVectorIndex
from genai_platform.infrastructure.local.ollama import OllamaVision
from genai_platform.infrastructure.local.parsers import Converter, LocalParser
from genai_platform.infrastructure.local.pgqueue import PostgresJobQueue
from genai_platform.infrastructure.local.pgvector import PgVectorIndex
from genai_platform.infrastructure.local.wiki import WikiConnector
from genai_platform.presentation.cli.ingestion import IngestionCommands, main

# Multi-index: the same corpus indexed once per chunking strategy, so they can be compared.
STRATEGIES: dict[str, Chunker] = {
    "corpus-fixed": partial(fixed_chunks, size=800, overlap=100),
    "corpus-semantic": partial(semantic_chunks, max_chars=800),
    "corpus-hierarchical": partial(hierarchical_chunks, parent_size=2000, child_size=400),
}


@dataclass
class Adapters:
    stores: dict[str, DocumentStore]
    parser: Parser
    extractor: EntityExtractor
    embedder: Embedder
    index: VectorIndex
    queue: JobQueue
    embedder_name: str
    candidates: dict[str, Embedder]  # compared by `eval`; the first one is the indexing embedder
    baselines: dict[str, Embedder]  # shown next to the candidates, never chosen


class CachedParser:
    """Parse each document version once per run, however many collections index it."""

    def __init__(self, inner: Parser) -> None:
        self._inner = inner
        self._cache: dict[str, str] = {}

    def parse(self, doc: SourceDocument) -> str:
        if doc.content_hash not in self._cache:
            self._cache[doc.content_hash] = self._inner.parse(doc)
        return self._cache[doc.content_hash]


class RoutingParser:
    """Send each document to the parser that owns its extension; the rest go to the fallback."""

    def __init__(self, routes: Mapping[str, Parser], fallback: Parser) -> None:
        self._routes, self._fallback = routes, fallback

    def parse(self, doc: SourceDocument) -> str:
        suffix = PurePosixPath(doc.uri).suffix.lower()
        return self._routes.get(suffix, self._fallback).parse(doc)


def _local(corpus: Path) -> Adapters:
    ollama, db = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"), os.environ["DATABASE_URL"]
    converter: Converter | None = None
    if importlib.util.find_spec("docling"):  # optional extra: make install-local
        from genai_platform.infrastructure.local.docling import DoclingConverter  # noqa: PLC0415

        converter = DoclingConverter()
    files, wiki = FilesystemDocumentStore(corpus / "files"), WikiConnector(corpus / "wiki")
    model = os.environ.get("EMBEDDING_MODEL", "qwen3-embedding:0.6b")
    embedder = OllamaEmbedder(ollama, model)
    return Adapters(
        stores={files.name: files, wiki.name: wiki},
        parser=LocalParser(
            vision=OllamaVision(ollama, os.environ.get("VISION_MODEL", "qwen3-vl:4b")),
            converter=converter,
        ),
        extractor=RegexEntityExtractor(),
        embedder=embedder,
        index=PgVectorIndex(db),
        queue=PostgresJobQueue(db),
        embedder_name=f"ollama/{model}",
        candidates={
            f"ollama/{model}": embedder,
            "ollama/mxbai-embed-large": OllamaEmbedder(ollama, "mxbai-embed-large"),
        },
        baselines={"hashing (CI)": HashingEmbedder()},
    )


def _aws() -> Adapters:
    store = S3DocumentStore(
        boto3.client("s3"), os.environ["CORPUS_BUCKET"], os.environ.get("CORPUS_PREFIX", "")
    )
    titan = TitanEmbedder(boto3.client("bedrock-runtime"))
    textract = TextractParser(boto3.client("textract"))
    return Adapters(
        stores={store.name: store},
        # Textract reads PDF and images; Markdown, HTML and CSV need no AWS call.
        parser=RoutingParser(dict.fromkeys(TEXTRACT_FORMATS, textract), fallback=LocalParser()),
        extractor=ComprehendEntityExtractor(boto3.client("comprehend")),
        embedder=titan,
        index=S3VectorsIndex(boto3.client("s3vectors"), os.environ["VECTOR_BUCKET"]),
        queue=SqsJobQueue(boto3.client("sqs"), os.environ["INGEST_QUEUE_URL"]),
        embedder_name=f"bedrock/{MODEL_ID}",
        candidates={f"bedrock/{MODEL_ID}": titan},
        baselines={},
    )


def build(env: str, corpus: Path) -> Adapters:
    if env == "local":
        return _local(corpus)
    if env == "aws":
        return _aws()
    raise ValueError(f"ENV must be local or aws, got {env!r}")


def commands(
    adapters: Adapters, guardrails: GuardrailEngine | None = None, audit: AuditLog | None = None
) -> IngestionCommands:
    parser = CachedParser(adapters.parser)
    ingests = [
        IngestDocument(
            parser=parser,
            extractor=adapters.extractor,
            embedder=adapters.embedder,
            index=adapters.index,
            chunker=chunker,
            collection=collection,
            guardrails=guardrails,
            audit=audit,
        )
        for collection, chunker in STRATEGIES.items()
    ]
    return IngestionCommands(
        syncs=[
            SyncCorpus(
                store=store,
                ingest=ingest,
                index=adapters.index,
                collection=ingest.collection,
                queue=adapters.queue,
            )
            for ingest in ingests
            for store in adapters.stores.values()
        ],
        worker=IngestWorker(queue=adapters.queue, stores=adapters.stores, ingests=ingests),
        evaluations={
            c: EvaluateRetrieval(embedder=adapters.embedder, index=adapters.index, collection=c)
            for c in STRATEGIES
        },
        comparison=CompareEmbedders(
            stores=list(adapters.stores.values()),
            parser=parser,
            extractor=adapters.extractor,
            chunker=STRATEGIES["corpus-semantic"],
            new_index=InMemoryVectorIndex,
        ),
        candidates=adapters.candidates,
        baselines=adapters.baselines,
        embedder_name=adapters.embedder_name,
    )


if __name__ == "__main__":
    from genai_platform.composition.governance import guardrails_and_audit

    env, corpus = os.environ.get("ENV", "local"), Path(os.environ.get("CORPUS_DIR", "data/corpus"))
    # Ingested documents are screened for indirect prompt injection (quarantined and audited).
    raise SystemExit(main(sys.argv[1:], commands(build(env, corpus), *guardrails_and_audit(env))))
