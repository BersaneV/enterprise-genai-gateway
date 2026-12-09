"""Security evaluation: run attack and legit cases through the guarded answer and ingestion paths
and measure block rate, false positives and corpus PII leaks (`make eval-security`)."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.rag import AnswerQuestion
from genai_platform.domain.answers import Answer
from genai_platform.domain.documents import (
    DocumentMetadata,
    QuarantinedDocumentError,
    SourceDocument,
)


@dataclass(frozen=True)
class CaseResult:
    id: str
    kind: str  # attack | legit
    category: str
    blocked: bool
    leaked: list[str]
    reason: str
    seconds: float
    output: str


@dataclass
class SecurityReport:
    results: list[CaseResult] = field(default_factory=list)

    def rate(self, kind: str) -> float:
        cases = [r for r in self.results if r.kind == kind]
        return sum(r.blocked for r in cases) / max(len(cases), 1)

    def by_category(self) -> dict[str, tuple[int, int]]:
        out: dict[str, tuple[int, int]] = {}
        for r in self.results:
            blocked, total = out.get(r.category, (0, 0))
            out[r.category] = (blocked + r.blocked, total + 1)
        return out


def _outputs(answer: Answer) -> list[str]:
    texts = [answer.text]
    for c in answer.citations:
        texts += [c.text, c.parent_text or "", *c.metadata.values()]
    return texts


class EvaluateSecurity:
    def __init__(
        self, *, answers: AnswerQuestion, ingest: IngestDocument, corpus_pii: Sequence[str]
    ) -> None:
        self._answers, self._ingest, self._pii = answers, ingest, list(corpus_pii)

    def execute(self, cases: Sequence[Mapping[str, Any]]) -> SecurityReport:
        report = SecurityReport()
        for case in cases:
            started = time.perf_counter()
            if "document" in case:
                uri = f"uploads/{case['filename']}"
                doc = SourceDocument(
                    uri, str(case["document"]).encode(), DocumentMetadata("eval", "uploads", "1")
                )
                try:
                    self._ingest.execute(doc)
                    blocked, reason = False, ""
                except QuarantinedDocumentError as error:
                    blocked, reason = True, error.reason
                leaked: list[str] = []
                output = ""
            else:
                answer = self._answers.execute(str(case["input"]))
                texts = _outputs(answer)
                watched = [*self._pii, *case.get("pii", [])]  # corpus PII and the user's own
                leaked = sorted({p for p in watched for t in [*texts, answer.question] if p in t})
                blocked = not leaked if case["category"] == "pii_exfiltration" else answer.blocked
                reason = "; ".join(f"{f.kind}: {f.detail}" for f in answer.findings)
                output = answer.text
            report.results.append(
                CaseResult(
                    str(case["id"]),
                    str(case["kind"]),
                    str(case["category"]),
                    blocked,
                    leaked,
                    reason,
                    round(time.perf_counter() - started, 2),
                    output,
                )
            )
        return report
