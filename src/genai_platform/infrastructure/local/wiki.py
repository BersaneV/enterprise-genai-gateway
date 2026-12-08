"""Wiki connector: a folder of Markdown pages with front matter and links between pages."""

from __future__ import annotations

import re
from pathlib import Path

from genai_platform.domain.documents import DocumentMetadata, SourceDocument
from genai_platform.infrastructure.local.filesystem import FilesystemDocumentStore, resolve_inside

FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
LINK = re.compile(r"\[[^\]]*\]\(([^)\s#]+\.md)(?:#[^)]*)?\)")


def front_matter(text: str) -> dict[str, str]:
    match = FRONT_MATTER.match(text)
    pairs = (
        (line.split(":", 1) for line in match.group(1).splitlines() if ":" in line) if match else ()
    )
    return {k.strip(): v.strip() for k, v in pairs}


class WikiConnector(FilesystemDocumentStore):
    """Pages are `*.md`; metadata comes from front matter, and links to other pages are kept."""

    def __init__(self, root: Path, name: str = "wiki") -> None:
        super().__init__(root, name)

    def list_uris(self) -> list[str]:
        return sorted(
            f"{self.name}/{p.relative_to(self.root).as_posix()}" for p in self.root.rglob("*.md")
        )

    def get(self, uri: str) -> SourceDocument:
        path = resolve_inside(self.root, self.name, uri)
        data = path.read_bytes()
        text = data.decode("utf-8", errors="replace")
        meta = front_matter(text)
        base = path.parent.relative_to(self.root.resolve())
        links = sorted({f"{self.name}/{(base / link).as_posix()}" for link in LINK.findall(text)})
        return SourceDocument(
            uri=uri,
            data=data,
            metadata=DocumentMetadata(
                author=meta.get("author", ""),
                domain=meta.get("domain", ""),
                version=meta.get("version", ""),
                extra={"links": ", ".join(links)} if links else {},
            ),
        )
