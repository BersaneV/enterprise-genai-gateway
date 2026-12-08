"""Rule-based entity extraction: control IDs, emails, phones, dates and URLs."""

from __future__ import annotations

import re

from genai_platform.domain.documents import Entity

PATTERNS = {
    "CONTROL_ID": re.compile(r"\b[A-Z]{2}-\d{1,2}(?:\(\d{1,2}\))?(?![\w-])"),
    "EMAIL": re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),
    "PHONE": re.compile(r"\+\d{1,3}[-\s]\d{3}[-\s]\d{4}\b"),
    "DATE": re.compile(
        r"\b\d{4}-\d{2}-\d{2}\b|\b(?:January|February|March|April|May|June|July|August|September"
        r"|October|November|December) \d{1,2}, \d{4}\b"
    ),
    "URL": re.compile(r"https?://[^\s)>\]]+"),
}


class RegexEntityExtractor:
    def extract(self, text: str) -> list[Entity]:
        found = (
            Entity(kind, m.group(0)) for kind, rx in PATTERNS.items() for m in rx.finditer(text)
        )
        return list(dict.fromkeys(found))
