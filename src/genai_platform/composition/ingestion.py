"""Composition root for ingestion and its CLI. ENV=local (default) or ENV=aws picks the adapters.

python -m genai_platform.composition.ingestion ingest data/corpus
python -m genai_platform.composition.ingestion eval evals/golden/slice-01.json
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from dataclasses import dataclass
from datetime import date
from functools import partial
from pathlib import Path

import boto3

from genai_platform.application.evaluation import EvaluateRetrieval, GoldenCase, RetrievalReport
from genai_platform.application.ingestion import (
    Chunker,
    IngestDocument,
    IngestWorker,
    SyncCorpus,
    SyncReport,
)
from genai_platform.application.ports import (
    DocumentStore,
    Embedder,
    EntityExtractor,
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
from genai_platform.infrastructure.aws.textract import TextractParser
from genai_platform.infrastructure.aws.titan import MODEL_ID, TitanEmbedder
from genai_platform.infrastructure.local.embedders import OllamaEmbedder
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.filesystem import FilesystemDocumentStore
from genai_platform.infrastructure.local.ollama import OllamaVision
from genai_platform.infrastructure.local.parsers import Converter, LocalParser
from genai_platform.infrastructure.local.pgqueue import PostgresJobQueue
from genai_platform.infrastructure.local.pgvector import PgVectorIndex
from genai_platform.infrastructure.local.wiki import WikiConnector
from genai_platform.presentation.cli.reports import (
    ingestion_table,
    retrieval_json,
    retrieval_markdown,
)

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


class CachedParser:
    """Parse each document version once per run, however many collections index it."""

    def __init__(self, inner: Parser) -> None:
        self._inner = inner
        self._cache: dict[str, str] = {}

    def parse(self, doc: SourceDocument) -> str:
        if doc.content_hash not in self._cache:
            self._cache[doc.content_hash] = self._inner.parse(doc)
        return self._cache[doc.content_hash]


def _local(corpus: Path) -> Adapters:
    ollama, db = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"), os.environ["DATABASE_URL"]
    converter: Converter | None = None
    if importlib.util.find_spec("docling"):  # optional extra: make install-local
        from genai_platform.infrastructure.local.docling import DoclingConverter  # noqa: PLC0415

        converter = DoclingConverter()
    files, wiki = FilesystemDocumentStore(corpus / "files"), WikiConnector(corpus / "wiki")
    model = os.environ.get("EMBEDDING_MODEL", "qwen3-embedding:0.6b")
    return Adapters(
        stores={files.name: files, wiki.name: wiki},
        parser=LocalParser(
            vision=OllamaVision(ollama, os.environ.get("VISION_MODEL", "qwen3-vl:4b")),
            converter=converter,
        ),
        extractor=RegexEntityExtractor(),
        embedder=OllamaEmbedder(ollama, model),
        index=PgVectorIndex(db),
        queue=PostgresJobQueue(db),
        embedder_name=f"ollama/{model}",
    )


def _aws() -> Adapters:
    store = S3DocumentStore(
        boto3.client("s3"), os.environ["CORPUS_BUCKET"], os.environ.get("CORPUS_PREFIX", "")
    )
    return Adapters(
        stores={store.name: store},
        parser=TextractParser(boto3.client("textract")),
        extractor=ComprehendEntityExtractor(boto3.client("comprehend")),
        embedder=TitanEmbedder(boto3.client("bedrock-runtime")),
        index=S3VectorsIndex(boto3.client("s3vectors"), os.environ["VECTOR_BUCKET"]),
        queue=SqsJobQueue(boto3.client("sqs"), os.environ["INGEST_QUEUE_URL"]),
        embedder_name=f"bedrock/{MODEL_ID}",
    )


def build(env: str, corpus: Path) -> Adapters:
    if env == "local":
        return _local(corpus)
    if env == "aws":
        return _aws()
    raise ValueError(f"ENV must be local or aws, got {env!r}")


def ingest(adapters: Adapters) -> dict[str, SyncReport]:
    parser = CachedParser(adapters.parser)
    results: dict[str, SyncReport] = {}
    for collection, chunker in STRATEGIES.items():
        use_case = IngestDocument(
            parser=parser,
            extractor=adapters.extractor,
            embedder=adapters.embedder,
            index=adapters.index,
            chunker=chunker,
            collection=collection,
        )
        removed: list[str] = []
        for store in adapters.stores.values():
            sync = SyncCorpus(
                store=store,
                ingest=use_case,
                index=adapters.index,
                collection=collection,
                queue=adapters.queue,
            )
            removed += sync.execute().removed
        report = IngestWorker(queue=adapters.queue, stores=adapters.stores, ingest=use_case).run()
        report.removed = removed
        results[collection] = report
    return results


def evaluate(adapters: Adapters, golden: Path) -> dict[str, RetrievalReport]:
    cases = [GoldenCase(**c) for c in json.loads(golden.read_text(encoding="utf-8"))]
    return {
        collection: EvaluateRetrieval(
            embedder=adapters.embedder, index=adapters.index, collection=collection
        ).execute(cases)
        for collection in STRATEGIES
    }


def main(argv: list[str]) -> int:
    command, target = argv
    env = os.environ.get("ENV", "local")
    if command == "ingest":
        print(ingestion_table(ingest(build(env, Path(target)))))
        return 0
    adapters = build(env, Path("data/corpus"))
    reports, today = evaluate(adapters, Path(target)), date.today()
    out = Path("evals/reports/slice-01-retrieval")
    markdown = retrieval_markdown(reports, adapters.embedder_name, today)
    out.with_suffix(".md").write_text(markdown, encoding="utf-8")
    out.with_suffix(".json").write_text(
        retrieval_json(reports, adapters.embedder_name, today) + "\n", encoding="utf-8"
    )
    print(markdown)
    return 0 if all(r.hit_rate == 1 for r in reports.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
