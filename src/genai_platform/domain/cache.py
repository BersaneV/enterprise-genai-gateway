"""The answer cache: what is stored, how a question becomes a key, what two questions must share to
count as the same one, and the fingerprint that scopes an entry to a permission boundary. No IO."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass

from genai_platform.domain.answers import Citation
from genai_platform.domain.governance import LineageLink
from genai_platform.domain.guardrails import Finding

# Words that flip the meaning of a question while barely moving its embedding.
_NEGATIONS = frozenset({"not", "no", "never", "without", "except", "nor", "cannot"})
_TERM = re.compile(r"[a-z0-9]+(?:[-.][a-z0-9]+)*")


@dataclass(frozen=True)
class CachedAnswer:
    answer_id: str  # the request that paid for the model
    text: str
    citations: tuple[Citation, ...]  # PII masked, as served the first time
    confidence: float
    prompt: str
    model: str
    domains: tuple[str, ...]  # document domains of the passages: checked again before serving
    terms: tuple[str, ...] = ()  # identifiers, numbers and negations of the question
    findings: tuple[Finding, ...] = ()  # what the output guardrail did to the text
    links: tuple[LineageLink, ...] = ()
    truncated: bool = False


def question_key(question: str) -> str:
    """Exact cache key: the question (already PII masked), ignoring case and spacing."""
    return hashlib.sha256(" ".join(question.casefold().split()).encode()).hexdigest()


def guard_terms(question: str) -> tuple[str, ...]:
    """What a semantic match must share exactly: "AC-7" is not "AC-2", "30 days" is not "90 days"
    and "not allowed" is not "allowed", however close their embeddings are."""
    text = question.casefold().replace(chr(0x2019), "'")  # a typographic apostrophe
    found = {t for t in _TERM.findall(text) if t in _NEGATIONS or any(c.isdigit() for c in t)}
    if "n't" in text:
        found.add("not")
    return tuple(sorted(found))


def _plain(value: object) -> object:
    if isinstance(value, set | frozenset):
        return sorted(value)
    if isinstance(value, Mapping):
        return dict(value)
    if is_dataclass(value):
        return {f.name: getattr(value, f.name) for f in fields(value)}
    raise TypeError(f"cannot fingerprint {type(value).__name__}")


def fingerprint(value: object) -> str:
    """A hash of plain data and dataclasses that is stable across processes."""
    return hashlib.sha256(json.dumps(value, default=_plain).encode()).hexdigest()
