"""Oracle (4) DocumentStore: filesystem, wiki and S3 behave the same."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from genai_platform.application.ports import DocumentStore
from genai_platform.infrastructure.aws.s3 import S3DocumentStore
from genai_platform.infrastructure.local.filesystem import FilesystemDocumentStore
from genai_platform.infrastructure.local.wiki import WikiConnector

META = {"author": "Ada", "domain": "security", "version": "3"}
Seed = Callable[[str, bytes], None]


def _filesystem(tmp_path: Path) -> tuple[DocumentStore, Seed]:
    def seed(rel: str, data: bytes) -> None:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
        (tmp_path / f"{rel}.meta.json").write_text(json.dumps(META), encoding="utf-8")

    return FilesystemDocumentStore(tmp_path, name="files"), seed


def _wiki(tmp_path: Path) -> tuple[DocumentStore, Seed]:
    def seed(rel: str, data: bytes) -> None:
        front = "".join(f"{k}: {v}\n" for k, v in META.items())
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(f"---\n{front}---\n".encode() + data)

    return WikiConnector(tmp_path, name="files"), seed


@pytest.fixture(params=["filesystem", "wiki", "s3"])
def store_and_seed(
    request: pytest.FixtureRequest, tmp_path: Path, aws_env: None
) -> Iterator[tuple[DocumentStore, Seed]]:
    if request.param == "filesystem":
        yield _filesystem(tmp_path)
    elif request.param == "wiki":
        yield _wiki(tmp_path)
    else:
        with mock_aws():
            s3 = boto3.client("s3", region_name="us-east-1")
            s3.create_bucket(Bucket="corpus")

            def seed(rel: str, data: bytes) -> None:
                s3.put_object(Bucket="corpus", Key=f"docs/{rel}", Body=data, Metadata=META)

            yield S3DocumentStore(s3, bucket="corpus", prefix="docs/", name="files"), seed


def test_lists_seeded_documents_with_store_prefix(store_and_seed: tuple[DocumentStore, Seed]) -> None:
    store, seed = store_and_seed
    seed("b/two.md", b"# Two\n")
    seed("one.md", b"# One\n")
    assert store.name == "files"
    assert store.list_uris() == ["files/b/two.md", "files/one.md"]


def test_get_returns_content_and_metadata(store_and_seed: tuple[DocumentStore, Seed]) -> None:
    store, seed = store_and_seed
    seed("policy.md", b"# Policy\nBody text.\n")
    doc = store.get("files/policy.md")
    assert doc.uri == "files/policy.md"
    assert doc.data.endswith(b"# Policy\nBody text.\n")
    assert (doc.metadata.author, doc.metadata.domain, doc.metadata.version) == ("Ada", "security", "3")
    assert len(doc.content_hash) == 64


def test_unknown_document_raises_key_error(store_and_seed: tuple[DocumentStore, Seed]) -> None:
    store, _ = store_and_seed
    with pytest.raises(KeyError):
        store.get("files/missing.md")
