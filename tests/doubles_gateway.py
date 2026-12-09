"""Deterministic doubles and builders of the slice 5a oracle (frozen at the oracle commit).

* FakeClock: time moves only when a test (or a backoff sleep) moves it; nothing sleeps for real.
* FakeProvider: an LLMProvider that answers, fails, fails a number of times, or hangs until released.
* catalog_file: a models.yaml with sensible defaults and per-test overrides.
* gateway_app: the HTTP API over an in-memory corpus, the real gateway and a local JWT identity.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import yaml
from doubles_rag import OverlapReranker
from fastapi.testclient import TestClient

from genai_platform.application.gateway import ModelGateway
from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.ports import Completion, LLMError, LLMProvider
from genai_platform.application.rag import AnswerQuestion
from genai_platform.domain.agents import AccessPolicy
from genai_platform.domain.answers import Message
from genai_platform.domain.chunking import hierarchical_chunks
from genai_platform.domain.documents import DocumentMetadata, SourceDocument
from genai_platform.infrastructure.local.catalog import FileModelCatalog
from genai_platform.infrastructure.local.embedders import HashingEmbedder
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.identity import LocalJwtIdentity
from genai_platform.infrastructure.local.memory import (
    InMemoryAuditLog,
    InMemoryConversationStore,
    InMemoryVectorIndex,
)
from genai_platform.infrastructure.local.metrics import InMemoryMetrics
from genai_platform.infrastructure.local.parsers import LocalParser
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.infrastructure.local.quota import InMemoryQuotaStore
from genai_platform.presentation.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
START = 1_800_000_000.0  # divisible by 60 and 3600: fixed windows start exactly here
SECRET = b"oracle-signing-secret-of-at-least-32-bytes"
AUDIENCE = "genai-gateway"


class FakeClock:
    """The clock port: `sleep` moves time (a backoff is a wait), `advance` moves it explicitly."""

    def __init__(self, start: float = START) -> None:
        self.t = start
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeProvider:
    """An LLMProvider with a script. `mode`: ok | down | slow (blocks until `release()`)
    `fail_first`: the first n calls raise LLMError, then it answers.
    `latency`: seconds of FakeClock time every successful call takes (feeds the latency metric)."""

    def __init__(self, model: str, *, mode: str = "ok", fail_first: int = 0, text: str | None = None,
                 tokens: tuple[int, int] = (10, 5), latency: float = 0.0, clock: FakeClock | None = None) -> None:  # fmt: skip
        self.model, self.mode, self.fail_first, self.tokens = model, mode, fail_first, tokens
        self.text = text if text is not None else f"Answer from {model} [1]."
        self.latency, self.clock = latency, clock
        self.calls: list[dict[str, Any]] = []
        self._released = threading.Event()

    def release(self) -> None:
        self._released.set()

    def _enter(self, messages: Sequence[Message], system: str) -> None:
        self.calls.append({"system": system, "messages": list(messages)})
        if self.mode == "down" or len(self.calls) <= self.fail_first:
            raise LLMError(f"{self.model} is down")
        if self.mode == "slow":
            self._released.wait(10)
        if self.latency and self.clock:
            self.clock.advance(self.latency)

    def complete(self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0) -> Completion:  # fmt: skip
        self._enter(messages, system)
        return Completion(self.text, self.tokens[0], self.tokens[1], "end_turn")

    def stream(self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0) -> Iterator[str]:  # fmt: skip
        self._enter(messages, system)
        if self.mode == "breaks_midway":
            yield "first words "
            raise LLMError(f"{self.model} dropped the connection")
        yield from (w + " " for w in self.text.split())


class FakeProviders:
    def __init__(self, providers: Mapping[str, LLMProvider]) -> None:
        self.providers = dict(providers)

    def provider(self, model: str) -> LLMProvider:
        return self.providers[model]

    def release_all(self) -> None:
        for p in self.providers.values():
            if isinstance(p, FakeProvider):
                p.release()


MODELS = {
    "small": {"tier": "small", "cost": {"input_per_1k": 0.0002, "output_per_1k": 0.0006}, "roles": ["*"]},
    "large": {"tier": "large", "cost": {"input_per_1k": 0.003, "output_per_1k": 0.015}, "roles": ["compliance-analyst"]},
    "backup": {"tier": "small", "cost": {"input_per_1k": 0.0003, "output_per_1k": 0.0009}, "roles": ["*"]},
}  # fmt: skip


def catalog_file(path: Path, *, models: Mapping[str, Any] | None = None, **sections: Any) -> Path:
    """Write a models.yaml. Keyword sections (routing=, resilience=, limits=) update the defaults."""
    data: dict[str, Any] = {
        "version": "1.0.0",
        "models": dict(models or MODELS),
        "routing": {"strategy": "static", "default": "small", "small": "small", "large": "large",
                    "complexity_threshold": 0.5, "metric": "latency", "max_error_rate": 0.5,
                    "min_samples": 3, "cascade": ["small", "large", "backup"]},
        "resilience": {"call_timeout_ms": 1000, "attempts_per_model": 1, "backoff_base_ms": 200,
                       "backoff_cap_ms": 5000, "backoff_jitter": 0.5, "breaker_failures": 3,
                       "breaker_reset_seconds": 30},
        "limits": {},
    }  # fmt: skip
    for name, values in sections.items():
        data[name] = {**data.get(name, {}), **values}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def make_gateway(tmp_path: Path, providers: Mapping[str, LLMProvider], clock: FakeClock,
                 audit: InMemoryAuditLog | None = None, **sections: Any) -> tuple[ModelGateway, InMemoryMetrics, Path]:  # fmt: skip
    path = catalog_file(tmp_path / "models.yaml", **sections)
    metrics = InMemoryMetrics()
    gateway = ModelGateway(
        catalog=FileModelCatalog(path), providers=FakeProviders(providers),
        quota=InMemoryQuotaStore(), metrics=metrics, clock=clock, audit=audit,
    )  # fmt: skip
    return gateway, metrics, path


# --- the HTTP API over an in-memory corpus ---------------------------------------------------------

DOCS = [
    ("files/policies/password-standard.md", "identity", "Password standard: passwords are rotated every 90 days and never shared between employees."),
    ("files/policies/payroll-retention.md", "records-management", "Payroll retention: payroll records are retained for seven years and then destroyed by People Operations."),
]  # fmt: skip
ACCESS = AccessPolicy({"employee": frozenset({"identity", "training"}),
                       "compliance-analyst": frozenset({"identity", "training", "records-management"})})  # fmt: skip
PASSWORDS = "How often are passwords rotated for employees?"
PAYROLL = "How long are payroll records retained before they are destroyed?"


class Api:
    def __init__(self, client: TestClient, identity: LocalJwtIdentity, audit: InMemoryAuditLog,
                 gateway: ModelGateway, clock: FakeClock, providers: FakeProviders, metrics: InMemoryMetrics,
                 path: Path) -> None:  # fmt: skip
        self.client, self.identity, self.audit, self.gateway = client, identity, audit, gateway
        self.clock, self.providers, self.metrics, self.catalog_path = clock, providers, metrics, path

    def token(self, subject: str = "ana", roles: Sequence[str] = ("employee",), ttl: int = 3600) -> dict[str, str]:  # fmt: skip
        return {"Authorization": f"Bearer {self.identity.issue(subject, list(roles), ttl_seconds=ttl)}"}

    def ask(self, question: str, *, who: str = "ana", roles: Sequence[str] = ("employee",), **extra: Any) -> Any:  # fmt: skip
        return self.client.post("/v1/answers", json={"question": question, **extra}, headers=self.token(who, roles))  # fmt: skip


def gateway_app(tmp_path: Path, providers: Mapping[str, LLMProvider] | None = None, **sections: Any) -> Api:
    clock = FakeClock()
    providers = providers or {name: FakeProvider(name) for name in MODELS}
    audit = InMemoryAuditLog()
    gateway, metrics, path = make_gateway(tmp_path, providers, clock, audit, **sections)
    index, embedder = InMemoryVectorIndex(), HashingEmbedder()
    ingest = IngestDocument(
        parser=LocalParser(), extractor=RegexEntityExtractor(), embedder=embedder, index=index,
        chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400), collection="gw",
    )  # fmt: skip
    for uri, domain, text in DOCS:
        ingest.execute(SourceDocument(uri, text.encode(), DocumentMetadata("Larkspur", domain, "1")))
    answers = AnswerQuestion(
        llm=next(iter(providers.values())), embedder=embedder, index=index, reranker=OverlapReranker(),
        prompts=YamlPromptRegistry(ROOT / "prompts"), conversations=InMemoryConversationStore(),
        collection="gw", sleep=lambda _: None, audit=audit, access=ACCESS,
    )  # fmt: skip
    identity = LocalJwtIdentity(SECRET, audience=AUDIENCE, issuer="genai-gateway-local", clock=clock.now)
    app = create_app(answers=answers, ingest=ingest, audit=audit, gateway=gateway, identity=identity)
    return Api(TestClient(app), identity, audit, gateway, clock, FakeProviders(providers), metrics, path)
