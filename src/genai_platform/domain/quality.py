"""Text normalization and data-quality rules applied before anything is indexed."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from genai_platform.domain.documents import InvalidDocumentError, SourceDocument

MIN_CHARS = 40
MAX_REPLACEMENT_RATIO = 0.02  # U+FFFD from a bad decode
MAX_DUPLICATE_LINE_RATIO = 0.5


def normalize(text: str) -> str:
    """NFKC, no control characters, joined hyphenated breaks, single spaces, one blank line max."""
    text = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


@dataclass(frozen=True)
class QualityReport:
    chars: int
    words: int
    replacement_ratio: float
    duplicate_line_ratio: float
    metadata_complete: bool
    warnings: tuple[str, ...] = field(default=())


def assess(doc: SourceDocument, text: str) -> QualityReport:
    """Measure the parsed text; raise InvalidDocumentError when a blocking rule fails."""
    lines = [line for line in text.splitlines() if line.strip()]
    duplicates = 1 - len(set(lines)) / max(len(lines), 1)
    warnings = [
        w
        for w, bad in [
            (f"shorter than {MIN_CHARS} characters", len(text) < MIN_CHARS),
            ("mostly repeated lines", duplicates > MAX_DUPLICATE_LINE_RATIO),
        ]
        if bad
    ]
    report = QualityReport(
        chars=len(text),
        words=len(text.split()),
        replacement_ratio=text.count("�") / max(len(text), 1),
        duplicate_line_ratio=duplicates,
        metadata_complete=all((doc.metadata.author, doc.metadata.domain, doc.metadata.version)),
        warnings=tuple(warnings),
    )
    errors = [
        e
        for e, bad in [
            ("no text extracted", not text.strip()),
            ("missing author, domain or version metadata", not report.metadata_complete),
            ("too many undecodable characters", report.replacement_ratio > MAX_REPLACEMENT_RATIO),
        ]
        if bad
    ]
    if errors:
        raise InvalidDocumentError(f"{doc.uri}: " + "; ".join(errors))
    return report
