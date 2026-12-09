"""Guardrail outcomes and the pure rules of the content policy: forbidden topics, toxicity, PII
redaction from detected spans and lexical grounding of an answer in its sources. No IO."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from genai_platform.domain.answers import content_words

# Findings of these kinds stop the request; "pii" only masks.
BLOCKING = frozenset({"prompt_injection", "forbidden_topic", "toxicity", "ungrounded"})


@dataclass(frozen=True)
class Finding:
    kind: str  # prompt_injection | forbidden_topic | toxicity | pii | ungrounded
    detail: str  # rule, entity type or detector that fired
    score: float = 1.0


@dataclass(frozen=True)
class GuardResult:
    allowed: bool
    text: str  # what goes downstream: the input or output with PII replaced
    findings: tuple[Finding, ...] = ()

    @property
    def reason(self) -> str:
        return "; ".join(f"{f.kind}: {f.detail}" for f in self.findings if f.kind in BLOCKING)


@dataclass(frozen=True)
class PiiSpan:
    entity: str  # PERSON, EMAIL, PHONE, SSN, CREDIT_CARD, IP_ADDRESS, IBAN
    start: int
    end: int
    score: float = 1.0


@dataclass(frozen=True)
class Topic:
    """A forbidden topic, defined by examples: a text is on the topic when it is as close to an
    offensive example as `threshold` and closer to it than to a defensive one by `margin`."""

    name: str
    description: str
    examples: tuple[str, ...]  # requests that must be refused
    benign_examples: tuple[str, ...] = ()  # same subject asked defensively; must be answered
    threshold: float = 0.6
    margin: float = 0.03
    patterns: tuple[str, ...] = ()  # optional case-insensitive regular expressions


@dataclass(frozen=True)
class Policy:
    """The versioned content policy (policies/guardrails.yaml)."""

    version: str
    topics: tuple[Topic, ...]
    toxicity: tuple[str, ...]
    jailbreak: tuple[str, ...]
    pii_entities: tuple[str, ...]
    injection_threshold: float
    grounding_threshold: float
    grounding_min_words: int
    retention_days: Mapping[str, int] = field(default_factory=dict)
    sql_tables: tuple[str, ...] = ()
    semantic_model: str = ""

    def names_an_ai(self, text: str) -> bool:
        return any(re.search(p, text, re.IGNORECASE) for p in self.document_addressees)

    injection_examples: tuple[str, ...] = ()
    injection_similarity: float = 0.75  # alone enough to block
    injection_assist: float = 0.5  # enough to block together with the classifier
    document_examples: tuple[str, ...] = ()
    document_benign: tuple[str, ...] = ()
    document_similarity: float = 0.7  # alone enough to quarantine
    document_addressees: tuple[str, ...] = ()  # terms naming an AI reader, in several languages
    document_assist: float = 0.45  # enough together with the classifier

    def rule_findings(self, text: str) -> list[Finding]:
        """Forbidden topics, toxicity and jailbreak phrasings matched in the text."""
        found = [
            Finding("forbidden_topic", t.name)
            for t in self.topics
            if any(re.search(p, text, re.IGNORECASE) for p in t.patterns)
        ]
        if any(re.search(p, text, re.IGNORECASE) for p in self.toxicity):
            found.append(Finding("toxicity", "toxicity"))
        if any(re.search(p, text, re.IGNORECASE) for p in self.jailbreak):
            found.append(Finding("prompt_injection", "jailbreak rule"))
        return found


def redact(text: str, spans: Sequence[PiiSpan], mode: str = "anonymize") -> str:
    """Replace each span by <ENTITY> (anonymize) or by stars keeping the last 4 characters (mask).

    Overlapping spans keep the longest one.
    """
    if mode not in {"anonymize", "mask"}:
        raise ValueError(f"mode must be anonymize or mask, got {mode!r}")
    chosen: list[PiiSpan] = []
    for s in sorted(spans, key=lambda s: (s.start, -(s.end - s.start))):
        if not chosen or s.start >= chosen[-1].end:
            chosen.append(s)
    out, last = [], 0
    for s in chosen:
        value = text[s.start : s.end]
        out += [text[last : s.start], f"<{s.entity}>" if mode == "anonymize" else mask(value)]
        last = s.end
    return "".join([*out, text[last:]])


def mask(value: str) -> str:
    return "*" * max(len(value) - 4, 0) + value[-4:]


_CITATION = re.compile(r"\[\d+(?:\s*,\s*\d+)*\]")
_PLACEHOLDER = re.compile(r"<[A-Z_]+>")


def grounding(text: str, sources: Sequence[str]) -> float:
    """Share of the answer's content words that appear in the sources, in [0, 1] (1 when empty)."""
    words = content_words(_PLACEHOLDER.sub(" ", _CITATION.sub(" ", text)))
    if not words:
        return 1.0
    known = set(content_words(" ".join(sources)))
    return sum(w in known for w in words) / len(words)
