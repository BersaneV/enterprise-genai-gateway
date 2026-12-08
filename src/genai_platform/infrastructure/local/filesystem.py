"""DocumentStore over a folder; metadata comes from a `<file>.meta.json` sidecar."""

from __future__ import annotations

import json
from pathlib import Path

from genai_platform.domain.documents import DocumentMetadata, SourceDocument

SIDECAR = ".meta.json"


def resolve_inside(root: Path, name: str, uri: str) -> Path:
    """Map a store URI to a file under root; other store, '..' or missing is a KeyError."""
    prefix = f"{name}/"
    path = (root / uri.removeprefix(prefix)).resolve()
    if not uri.startswith(prefix) or not path.is_relative_to(root.resolve()) or not path.is_file():
        raise KeyError(uri)
    return path


class FilesystemDocumentStore:
    def __init__(self, root: Path, name: str = "files") -> None:
        self.root, self.name = Path(root), name

    def list_uris(self) -> list[str]:
        return sorted(
            f"{self.name}/{p.relative_to(self.root).as_posix()}"
            for p in self.root.rglob("*")
            if p.is_file() and not p.name.endswith(SIDECAR) and not p.name.startswith(".")
        )

    def get(self, uri: str) -> SourceDocument:
        path = resolve_inside(self.root, self.name, uri)
        sidecar = path.with_name(path.name + SIDECAR)
        meta = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else {}
        metadata = DocumentMetadata(
            author=str(meta.get("author", "")),
            domain=str(meta.get("domain", "")),
            version=str(meta.get("version", "")),
        )
        return SourceDocument(uri=uri, data=path.read_bytes(), metadata=metadata)
