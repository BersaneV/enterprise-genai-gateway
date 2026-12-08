"""EntityExtractor on Amazon Comprehend DetectEntities."""

from __future__ import annotations

from typing import Any

from genai_platform.domain.documents import Entity

MAX_BYTES = 100_000  # DetectEntities limit per request (UTF-8)


def _segments(text: str) -> list[str]:
    segments, current = [], ""
    for paragraph in text.split("\n\n"):
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate.encode()) <= MAX_BYTES:
            current = candidate
            continue
        segments.append(current)
        current = paragraph.encode()[:MAX_BYTES].decode(errors="ignore")
    return [s for s in [*segments, current] if s]


class ComprehendEntityExtractor:
    def __init__(self, client: Any, language: str = "en") -> None:
        self._comprehend, self._language = client, language

    def extract(self, text: str) -> list[Entity]:
        found = (
            Entity(e["Type"], e["Text"])
            for segment in _segments(text)
            for e in self._comprehend.detect_entities(Text=segment, LanguageCode=self._language)[
                "Entities"
            ]
        )
        return list(dict.fromkeys(found))
