"""DocumentStore on S3; author, domain and version are S3 user metadata (x-amz-meta-*)."""

from __future__ import annotations

from typing import Any

from genai_platform.domain.documents import DocumentMetadata, SourceDocument


class S3DocumentStore:
    def __init__(self, client: Any, bucket: str, prefix: str = "", name: str = "s3") -> None:
        self._s3, self._bucket, self._prefix, self.name = client, bucket, prefix, name

    def list_uris(self) -> list[str]:
        pages = self._s3.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix=self._prefix
        )
        keys = [o["Key"] for page in pages for o in page.get("Contents", [])]
        return sorted(
            f"{self.name}/{k.removeprefix(self._prefix)}" for k in keys if not k.endswith("/")
        )

    def get(self, uri: str) -> SourceDocument:
        if not uri.startswith(f"{self.name}/"):
            raise KeyError(uri)
        key = self._prefix + uri.removeprefix(f"{self.name}/")
        try:
            obj = self._s3.get_object(Bucket=self._bucket, Key=key)
        except self._s3.exceptions.NoSuchKey as error:
            raise KeyError(uri) from error
        meta = obj.get("Metadata", {})
        return SourceDocument(
            uri=uri,
            data=obj["Body"].read(),
            metadata=DocumentMetadata(
                meta.get("author", ""), meta.get("domain", ""), meta.get("version", "")
            ),
        )
