"""Local parser: Markdown, HTML and CSV with the standard library; binary formats are delegated.

PDF, DOCX and audio go to a converter (Docling); images go to a vision model (qwen3-vl). Without
them those formats raise UnsupportedFormatError, which keeps CI free of torch and Ollama.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import ClassVar, Protocol

from genai_platform.domain.documents import SourceDocument, UnsupportedFormatError
from genai_platform.infrastructure.local.wiki import FRONT_MATTER

IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
CONVERTED = {".pdf", ".docx", ".pptx", ".xlsx", ".mp3", ".wav", ".m4a"}


class Converter(Protocol):
    def convert(self, doc: SourceDocument) -> str: ...


class _HtmlToMarkdown(HTMLParser):
    BLOCKS: ClassVar = frozenset(
        {"p", "div", "section", "article", "table", "ul", "ol", "br", "tr"}
    )
    SKIP: ClassVar = frozenset({"script", "style", "head", "nav"})

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in {"td", "th"}:
            self.out.append(" | ")
        elif tag in self.BLOCKS:
            self.out.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self._skip -= 1
        elif tag in self.BLOCKS or tag[0] == "h":
            self.out.append("\n\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.out.append(re.sub(r"\s+", " ", data))


def html_to_markdown(html: str) -> str:
    parser = _HtmlToMarkdown()
    parser.feed(html)
    return "".join(parser.out)


def csv_to_markdown(text: str) -> str:
    """One paragraph per row, `column: value` pairs, so each row is retrievable on its own."""
    rows = list(csv.DictReader(io.StringIO(text)))
    return "\n\n".join("; ".join(f"{k}: {v}" for k, v in row.items() if k and v) for row in rows)


class LocalParser:
    def __init__(
        self,
        *,
        vision: Callable[[bytes], str] | None = None,
        converter: Converter | None = None,
    ) -> None:
        self._vision, self._converter = vision, converter

    def parse(self, doc: SourceDocument) -> str:
        suffix = Path(doc.uri).suffix.lower()
        if suffix in {".md", ".markdown", ".txt"}:
            return FRONT_MATTER.sub("", doc.data.decode("utf-8", errors="replace"), count=1)
        if suffix in {".html", ".htm"}:
            return html_to_markdown(doc.data.decode("utf-8", errors="replace"))
        if suffix == ".csv":
            return csv_to_markdown(doc.data.decode("utf-8-sig", errors="replace"))
        if suffix in IMAGES and self._vision:
            return self._vision(doc.data)
        if suffix in CONVERTED and self._converter:
            return self._converter.convert(doc)
        raise UnsupportedFormatError(
            f"{doc.uri}: no local parser configured for {suffix or 'files without extension'}"
        )
