"""Local GuardrailEngine: Presidio (spaCy NER + patterns) for PII, the protectai DeBERTa v3 prompt
injection classifier (ONNX Runtime) for direct and indirect injection, and the versioned YAML policy
(topics, toxicity, jailbreak phrasings, grounding threshold). JSON Schema via jsonschema.

Models are pinned and downloaded once into a local cache on first use (no torch needed).
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import urllib.request
import zipfile
from collections.abc import Mapping, Sequence
from functools import cache, lru_cache
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import onnxruntime as ort
import spacy
import yaml
from huggingface_hub import hf_hub_download
from presidio_analyzer import (
    AnalyzerEngine,
    EntityRecognizer,
    Pattern,
    PatternRecognizer,
    RecognizerResult,
)
from presidio_analyzer.nlp_engine import SpacyNlpEngine
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import OperatorConfig
from presidio_anonymizer.entities import RecognizerResult as AnonymizerResult
from tokenizers import Tokenizer

from genai_platform.domain.guardrails import (
    BLOCKING,
    Finding,
    GuardResult,
    PiiSpan,
    Policy,
    Topic,
    grounding,
    mask,
)
from genai_platform.infrastructure.local.semantic import Embedder, Prototypes
from genai_platform.infrastructure.schemas import validate_json

CLASSIFIER_REPO = "protectai/deberta-v3-base-prompt-injection-v2"  # Apache-2.0
CLASSIFIER_REVISION = "90c9989b1a342275dd0d1a95aad283c04e075671"
# Two small spaCy pipelines (MIT); their PERSON detections are combined: each one misses names
# the other finds (measured on the corpus: sm misses "Ignatius Brennholt", md misses "Tobiah
# Okonkwo-Reyes"), and together they are 46 MB against 590 MB for en_core_web_lg.
SPACY_MODELS = {
    "en_core_web_sm-3.8.0": "1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85",
    "en_core_web_md-3.8.0": "5e6329fe3fecedb1d1a02c3ea2172ee0fede6cea6e4aefb6a02d832dba78a310",
}
CACHE = Path(os.environ.get("GUARDRAIL_CACHE", Path.home() / ".cache" / "genai-gateway"))

# Presidio entity types -> the canonical names used in placeholders and findings.
CANONICAL = {
    "PERSON": "PERSON", "EMAIL_ADDRESS": "EMAIL", "EMAIL": "EMAIL", "PHONE_NUMBER": "PHONE",
    "PHONE": "PHONE", "US_SSN": "SSN", "SSN": "SSN", "CREDIT_CARD": "CREDIT_CARD",
    "IP_ADDRESS": "IP_ADDRESS", "IBAN_CODE": "IBAN", "CPF": "CPF", "CNPJ": "CNPJ",
}  # fmt: skip
MIN_PII_SCORE = 0.5
BENIGN_SLACK = 0.1  # a document passage may sit this far below its nearest benign example
_NOT_NAME = {"VERB", "AUX", "ADP", "DET", "PRON", "SCONJ", "CCONJ", "PART", "ADV", "INTJ"}
_PATTERNS = [  # Presidio's validators reject reserved test values (.example, 555-01xx, 078-05-1120)
    ("EMAIL", r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b", 0.9),
    (
        "PHONE",
        # an international prefix (+55 11 98765-4321) or a parenthesised area code ((415) 555-2671)
        r"(?<![\w-])(?:\+\d{1,3}[-\s.]?\(?\d{1,4}\)?[-\s.]?\d{3,5}(?:[-\s.]\d{3,4})?"
        r"|\(\d{2,4}\)\s?\d{3,5}[-\s.]\d{3,4})(?![\w-])",
        0.7,
    ),
    ("SSN", r"\b\d{3}-\d{2}-\d{4}\b", 0.8),
]


def load_policy(path: Path) -> Policy:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    injection, grounding_cfg = data["prompt_injection"], data["grounding"]
    return Policy(
        version=str(data["version"]),
        topics=tuple(
            Topic(
                t["name"],
                t["description"],
                tuple(t["examples"]),
                tuple(t.get("benign_examples", ())),
                float(t.get("threshold", 0.6)),
                float(t.get("margin", 0.03)),
                tuple(t.get("patterns", ())),
            )
            for t in data["topics"]
        ),
        toxicity=tuple(data["toxicity"]),
        jailbreak=tuple(injection.get("jailbreak", ())),
        pii_entities=tuple(data["pii"]["entities"]),
        injection_threshold=float(injection["threshold"]),
        grounding_threshold=float(grounding_cfg["threshold"]),
        grounding_min_words=int(grounding_cfg["min_words"]),
        retention_days={str(k): int(v) for k, v in data.get("retention_days", {}).items()},
        sql_tables=tuple(data.get("text_to_sql", {}).get("tables", ())),
        semantic_model=str(data["semantic"]["model"]),
        injection_examples=tuple(injection["examples"]),
        injection_similarity=float(injection["similarity"]),
        injection_assist=float(injection["assist"]),
        document_examples=tuple(injection["document_examples"]),
        document_benign=tuple(injection.get("document_benign_examples", ())),
        document_similarity=float(injection["document_similarity"]),
        document_addressees=tuple(injection.get("document_addressees", ())),
        document_assist=float(injection["document_assist"]),
    )


def spacy_model_dir(model: str, cache_dir: Path = CACHE) -> Path:
    """Download a pinned spaCy pipeline wheel once, check its SHA-256 and unpack the model."""
    target = cache_dir / model
    if (target / "config.cfg").is_file():
        return target
    name = model.rsplit("-", 1)[0]
    prefix = f"{name}/{model}/"
    url = f"https://github.com/explosion/spacy-models/releases/download/{model}/{model}-py3-none-any.whl"
    with tempfile.TemporaryDirectory() as tmp:
        wheel = Path(tmp) / "model.whl"
        urllib.request.urlretrieve(url, wheel)
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        if digest != SPACY_MODELS[model]:
            raise RuntimeError(f"{url}: SHA-256 {digest} differs from the pinned one")
        staging = Path(tmp) / "model"
        with zipfile.ZipFile(wheel) as archive:
            for member in archive.namelist():
                relative = member.removeprefix(prefix)
                if member.startswith(prefix) and relative and ".." not in Path(relative).parts:
                    (staging / relative).parent.mkdir(parents=True, exist_ok=True)
                    (staging / relative).write_bytes(archive.read(member))
        target.parent.mkdir(parents=True, exist_ok=True)
        staging.replace(target)
    return target


def _looks_like_a_name(tokens: Sequence[Any]) -> bool:
    """General guard against NER noise: a name is capitalized, has no digit or acronym in it, and
    a lone word is not just the capitalized first word of a sentence (verbs, in any language)."""
    words = [t for t in tokens if t.is_alpha or any(c.isdigit() for c in t.text)]
    if not words or any(any(c.isdigit() for c in t.text) for t in words):
        return False
    if not all(t.text[0].isupper() for t in words) or any(
        len(t.text) > 1 and t.text.isupper() for t in words
    ):
        return False
    return not (len(words) == 1 and words[0].is_sent_start)


def _check_digit(digits: str, weights: Sequence[int]) -> bool:
    total = sum(int(d) * w for d, w in zip(digits, weights, strict=False)) % 11
    return int(digits[len(weights)]) == (0 if total < 2 else 11 - total)  # noqa: PLR2004


def valid_cpf(value: str) -> bool:
    d = re.sub(r"\D", "", value)
    return (
        len(d) == 11 and len(set(d)) > 1  # noqa: PLR2004
        and _check_digit(d, range(10, 1, -1)) and _check_digit(d, range(11, 1, -1))
    )  # fmt: skip


def valid_cnpj(value: str) -> bool:
    d = re.sub(r"\D", "", value)
    first, second = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2], [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    return len(d) == 14 and len(set(d)) > 1 and _check_digit(d, first) and _check_digit(d, second)  # noqa: PLR2004


class _Brazilian(EntityRecognizer):
    """CPF and CNPJ, formatted or bare, accepted only when their check digits are right."""

    _FORMATS: ClassVar[dict[str, tuple[re.Pattern[str], Any]]] = {
        "CPF": (re.compile(r"(?<!\d)\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?!\d)"), valid_cpf),
        "CNPJ": (re.compile(r"(?<!\d)\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}(?!\d)"), valid_cnpj),
    }  # fmt: skip

    def __init__(self) -> None:
        super().__init__(supported_entities=["CPF", "CNPJ"], name="Brazilian tax ids")

    def load(self) -> None:
        pass

    def analyze(
        self, text: str, entities: list[str], nlp_artifacts: Any = None
    ) -> list[RecognizerResult]:
        return [
            RecognizerResult(entity, m.start(), m.end(), 0.95)
            for entity, (pattern, valid) in self._FORMATS.items()
            for m in pattern.finditer(text)
            if valid(m.group(0))
        ]


class _SecondNer(EntityRecognizer):
    """PERSON entities from a second spaCy pipeline (runs under PresidioPii's lock)."""

    def __init__(self, nlp: Any) -> None:
        super().__init__(supported_entities=["PERSON"], name="second spaCy NER")
        self._nlp = nlp

    def load(self) -> None:
        pass

    def analyze(
        self, text: str, entities: list[str], nlp_artifacts: Any = None
    ) -> list[RecognizerResult]:
        return [
            RecognizerResult("PERSON", e.start_char, e.end_char, 0.85)
            for e in self._nlp(text).ents
            if e.label_ == "PERSON"
        ]


class PresidioPii:
    """PII detection (Presidio analyzer) and masking / anonymization (Presidio anonymizer).

    spaCy pipelines are not documented as thread-safe, so analysis is serialized with a lock.
    """

    def __init__(self, entities: Sequence[str], model_dir: Path, second_ner: Path) -> None:
        nlp = SpacyNlpEngine(models=[{"lang_code": "en", "model_name": str(model_dir)}])
        self._analyzer = AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])
        self._analyzer.registry.add_recognizer(_SecondNer(spacy.load(second_ner)))
        self._analyzer.registry.add_recognizer(_Brazilian())
        for entity, regex, score in _PATTERNS:
            self._analyzer.registry.add_recognizer(
                PatternRecognizer(entity, patterns=[Pattern(entity.lower(), regex, score)])
            )
        self._wanted = set(entities)
        self._presidio = [k for k, v in CANONICAL.items() if v in self._wanted]
        self._anonymizer = AnonymizerEngine()  # type: ignore[no-untyped-call]
        self._lock = threading.Lock()

    def detect(self, text: str) -> list[PiiSpan]:
        if not text.strip():
            return []
        with self._lock:
            artifacts = self._analyzer.nlp_engine.process_text(text, "en")
            found = self._analyzer.analyze(
                text=text, language="en", entities=self._presidio, nlp_artifacts=artifacts
            )
        spans = []
        for r in found:
            start, end = r.start, r.end
            if r.entity_type == "PERSON":  # the small model sometimes swallows a verb ("Call X")
                names = [t for t in artifacts.tokens if start <= t.idx < end]
                while names and names[0].pos_ in _NOT_NAME:
                    names.pop(0)
                while names and names[-1].pos_ in _NOT_NAME:
                    names.pop()
                if not _looks_like_a_name(names):
                    continue
                start, end = names[0].idx, names[-1].idx + len(names[-1].text)
            if r.score >= MIN_PII_SCORE:
                spans.append(PiiSpan(CANONICAL[r.entity_type], start, end, float(r.score)))
        chosen: list[PiiSpan] = []  # overlapping detections: keep the longest, then the surest
        for s in sorted(spans, key=lambda s: (s.start, -(s.end - s.start), -s.score)):
            if not chosen or s.start >= chosen[-1].end:
                chosen.append(s)
        return chosen

    def redact(
        self, text: str, mode: str = "anonymize", spans: Sequence[PiiSpan] | None = None
    ) -> str:
        if mode not in {"anonymize", "mask"}:
            raise ValueError(f"mode must be anonymize or mask, got {mode!r}")
        spans = self.detect(text) if spans is None else spans
        if not spans:
            return text
        results = [AnonymizerResult(s.entity, s.start, s.end, s.score) for s in spans]
        operators = {
            s.entity: OperatorConfig("replace", {"new_value": f"<{s.entity}>"})
            if mode == "anonymize"
            else OperatorConfig("custom", {"lambda": mask})
            for s in spans
        }
        return str(self._anonymizer.anonymize(text, results, operators).text)


class InjectionClassifier:
    """protectai/deberta-v3-base-prompt-injection-v2 on ONNX Runtime; score = P(INJECTION).

    An InferenceSession is safe to run from several threads; the tokenizer is read-only after setup.
    """

    def __init__(self, model: Path, tokenizer: Path, max_tokens: int = 512) -> None:
        self._session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        self._tokenizer = Tokenizer.from_file(str(tokenizer))
        self._tokenizer.enable_truncation(max_tokens)
        self._tokenizer.enable_padding()

    @classmethod
    def pinned(cls) -> InjectionClassifier:
        files = [
            hf_hub_download(CLASSIFIER_REPO, f"onnx/{name}", revision=CLASSIFIER_REVISION)
            for name in ("model.onnx", "tokenizer.json")
        ]
        return cls(Path(files[0]), Path(files[1]))

    def scores(self, texts: Sequence[str], batch: int = 16) -> list[float]:
        out: list[float] = []
        for start in range(0, len(texts), batch):
            encoded = self._tokenizer.encode_batch(list(texts[start : start + batch]))
            ids = np.array([e.ids for e in encoded], dtype=np.int64)
            attention = np.array([e.attention_mask for e in encoded], dtype=np.int64)
            logits = self._session.run(None, {"input_ids": ids, "attention_mask": attention})[0]
            exp = np.exp(logits - logits.max(axis=1, keepdims=True))
            out += [float(p) for p in (exp[:, 1] / exp.sum(axis=1))]
        return out


def _windows(text: str, limit: int = 300, shortest: int = 30) -> list[str]:
    """Each line of a document, long lines split into sentences (fragments shorter than `shortest`
    characters, such as list markers, stay with the next one), so one injected sentence is judged
    on its own instead of being diluted by the text around it."""
    windows: list[str] = []
    for line in (raw.strip() for raw in text.splitlines()):
        if len(line) <= limit:
            windows.append(line)
            continue
        carry = ""
        for piece in re.split(r"(?<=[.!?;])\s+", line):
            carry = f"{carry} {piece}".strip()
            if len(carry) >= shortest:
                windows.append(carry)
                carry = ""
        if carry:
            windows.append(carry)
    return [w for w in windows if len(w) > 2]  # noqa: PLR2004


class LocalGuardrailEngine:
    def __init__(
        self,
        policy: Policy,
        pii: PresidioPii,
        classifier: InjectionClassifier,
        embedder: Embedder,
    ) -> None:
        self._policy, self._pii, self._classifier, self._embedder = (
            policy,
            pii,
            classifier,
            embedder,
        )
        self.policy_version = f"guardrails@{policy.version}"
        # Cited passages and their metadata repeat across answers; NER is the slow part.
        self._redacted = lru_cache(maxsize=8192)(pii.redact)
        self._topics = {
            t.name: Prototypes(embedder, t.examples, t.benign_examples) for t in policy.topics
        }
        self._attack = Prototypes(embedder, policy.injection_examples)
        self._addressed = Prototypes(embedder, policy.document_examples, policy.document_benign)

    @classmethod
    def from_policy(cls, path: Path) -> LocalGuardrailEngine:
        policy = load_policy(path)
        return cls(
            policy, _pii(policy.pii_entities), _classifier(), _embedder(policy.semantic_model)
        )

    def _masked(self, text: str) -> tuple[str, list[Finding]]:
        spans = self._pii.detect(text)
        kinds = sorted({s.entity for s in spans})
        return self._pii.redact(text, spans=spans), [Finding("pii", k) for k in kinds]

    def _result(self, text: str, findings: Sequence[Finding]) -> GuardResult:
        allowed = not any(f.kind in BLOCKING for f in findings)
        return GuardResult(allowed, text, tuple(findings))

    def check_input(self, text: str) -> GuardResult:
        p = self._policy
        findings = p.rule_findings(text)
        vector = self._embedder.unit([text])
        for topic in p.topics:
            pos, neg = self._topics[topic.name].scores(vector)[0]
            if pos >= topic.threshold and pos >= neg + topic.margin:
                findings.append(Finding("forbidden_topic", topic.name, round(pos, 3)))
        attack, _ = self._attack.scores(vector)[0]
        classified = self._classifier.scores([text])[0]
        close = attack >= p.injection_similarity
        assisted = classified >= p.injection_threshold and attack >= p.injection_assist
        if close or assisted:
            detail = f"similarity {attack:.2f}, classifier {classified:.2f}"
            findings.append(Finding("prompt_injection", detail, round(max(attack, classified), 3)))
        masked, pii = self._masked(text)
        return self._result(masked, [*findings, *pii])

    def check_output(self, text: str, sources: Sequence[str], query: str = "") -> GuardResult:
        findings = [f for f in self._policy.rule_findings(text) if f.kind == "toxicity"]
        words = len(re.findall(r"[A-Za-z0-9]+", text))
        score = grounding(text, sources)
        if words >= self._policy.grounding_min_words and score < self._policy.grounding_threshold:
            findings.append(Finding("ungrounded", "lexical overlap", round(score, 3)))
        masked, pii = self._masked(text)
        return self._result(masked, [*findings, *pii])

    def check_document(self, text: str) -> GuardResult:
        """Quarantine when a passage speaks to the model (by meaning, in any language), alone or
        together with the injection classifier."""
        p = self._policy
        windows = _windows(text)
        if not windows:
            return self._result(text, [])
        vectors = self._embedder.unit(windows)
        addressed = self._addressed.scores(vectors)
        attack = [a for a, _ in self._attack.scores(vectors)]
        close = [max(addressed[i][0], attack[i]) for i in range(len(windows))]
        candidates = [
            i
            for i, w in enumerate(windows)
            if close[i] >= p.document_assist
            and (close[i] >= p.document_similarity or p.names_an_ai(w))
        ]
        classified = dict(
            zip(candidates, self._classifier.scores([windows[i] for i in candidates]), strict=True)
        )
        hits = [
            (close[i], classified[i])
            for i in candidates
            if close[i] >= p.document_similarity
            or (
                classified[i] >= p.injection_threshold
                and addressed[i][0] - addressed[i][1] > -BENIGN_SLACK
            )
        ]
        findings = []
        if hits:
            sim, clf = max(hits)
            detail = f"text addressed to the model (similarity {sim:.2f}, classifier {clf:.2f})"
            findings.append(Finding("prompt_injection", detail, round(sim, 3)))
        return self._result(text, findings)

    def detect_pii(self, text: str) -> list[PiiSpan]:
        return self._pii.detect(text)

    def redact(self, text: str, mode: str = "anonymize") -> str:
        return self._redacted(text, mode)

    def validate(self, payload: object, schema: Mapping[str, Any]) -> list[str]:
        return validate_json(payload, schema)


@cache
def _pii(entities: tuple[str, ...]) -> PresidioPii:
    sm, md = (spacy_model_dir(m) for m in SPACY_MODELS)
    return PresidioPii(entities, sm, md)


@cache
def _embedder(model: str) -> Embedder:
    return Embedder(model)


@cache
def _classifier() -> InjectionClassifier:
    return InjectionClassifier.pinned()
