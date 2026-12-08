"""Chunking strategies. Spans keep their offsets: no text is lost and parents contain children.

- fixed: windows of `size` characters with `overlap`.
- semantic: structure-aware; a chunk is one paragraph (with the headings that introduce it), and a
  paragraph longer than `max_chars` is split at sentence ends. Boundaries follow the document's own
  structure, so editing one paragraph re-embeds only that paragraph.
- hierarchical: semantic parents (wide context) split into semantic children (precise retrieval).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_SENTENCE_END = re.compile(r"(?<=[.!?;:])\s+|\n")
_HEADING = re.compile(r"#{1,6}\s")
_BLANK_LINE = re.compile(r"\n[^\S\n]*\n")


@dataclass(frozen=True)
class TextSpan:
    start: int
    end: int
    text: str
    parent: int | None = None


def _skip_space(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _trimmed(text: str, start: int, end: int) -> TextSpan | None:
    start = _skip_space(text, start)
    while end > start and text[end - 1].isspace():
        end -= 1
    return TextSpan(start, end, text[start:end]) if end > start else None


def fixed_chunks(text: str, *, size: int, overlap: int = 0) -> list[TextSpan]:
    if not 0 <= overlap < size:
        raise ValueError("need 0 <= overlap < size")
    spans: list[TextSpan] = []
    start = _skip_space(text, 0)
    while start < len(text):
        end = min(start + size, len(text))
        span = _trimmed(text, start, end)
        if span:
            spans.append(span)
        if end == len(text):
            break
        start = _skip_space(text, max(end - overlap, start + 1))
    return spans


def _units(text: str, max_chars: int) -> list[TextSpan]:
    """Sentences and lines, trimmed; any unit longer than max_chars is cut into fixed pieces."""
    units: list[TextSpan] = []
    start = 0
    for match in [*_SENTENCE_END.finditer(text), None]:
        end = match.start() if match else len(text)
        span = _trimmed(text, start, end)
        if span and len(span.text) > max_chars:
            units += [
                TextSpan(s.start + span.start, s.end + span.start, s.text)
                for s in fixed_chunks(span.text, size=max_chars)
            ]
        elif span:
            units.append(span)
        start = match.end() if match else len(text)
    return units


def semantic_chunks(text: str, *, max_chars: int) -> list[TextSpan]:
    chunks: list[TextSpan] = []
    current: TextSpan | None = None
    has_body = False
    for unit in _units(text, max_chars):
        heading = bool(_HEADING.match(unit.text))
        # A paragraph break ends the chunk (so an edit cannot shift later boundaries) unless the
        # chunk so far is only headings, which stay glued to the paragraph they introduce.
        new_paragraph = current is not None and bool(
            _BLANK_LINE.search(text, current.end, unit.start)
        )
        if current and not (
            (heading and has_body)
            or (new_paragraph and has_body)
            or unit.end - current.start > max_chars
        ):
            current = TextSpan(current.start, unit.end, text[current.start : unit.end])
            has_body = has_body or not heading
            continue
        if current:
            chunks.append(current)
        current, has_body = unit, not heading
    return [*chunks, current] if current else chunks


def hierarchical_chunks(text: str, *, parent_size: int, child_size: int) -> list[TextSpan]:
    spans: list[TextSpan] = []
    for parent in semantic_chunks(text, max_chars=parent_size):
        index = len(spans)
        spans.append(parent)
        spans += [
            TextSpan(c.start + parent.start, c.end + parent.start, c.text, parent=index)
            for c in semantic_chunks(parent.text, max_chars=child_size)
        ]
    return spans
