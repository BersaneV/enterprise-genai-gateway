"""Deterministic doubles and builders of the slice 5b oracle (frozen at the oracle commit).

* ScriptedEmbedder: the hashing embedder, plus exact cosine similarities for chosen paraphrases.
* cache_app: the HTTP API over an in-memory corpus, the real gateway and a local JWT identity, with
  an answer cache; it keeps the quota store and the ingestion use case in reach of the test.
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from doubles_gateway import (
    AUDIENCE,
    DOCS,
    MODELS,
    ROOT,
    SECRET,
    FakeClock,
    FakeProvider,
    FakeProviders,
    catalog_file,
)
from doubles_rag import OverlapReranker
from fastapi.testclient import TestClient

from genai_platform.application.caching import AnswerCaching
from genai_platform.application.gateway import ModelGateway
from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.ports import LLMProvider
from genai_platform.application.rag import AnswerQuestion
from genai_platform.domain.agents import AccessPolicy
from genai_platform.domain.chunking import hierarchical_chunks
from genai_platform.domain.documents import DocumentMetadata, SourceDocument
from genai_platform.infrastructure.local.answer_cache import InMemoryAnswerCache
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

ACCESS = AccessPolicy(
    {
        "employee": frozenset({"identity", "training", "uploads"}),
        "compliance-analyst": frozenset(
            {"identity", "training", "records-management", "uploads"}
        ),
    }
)
ANALYST = ("compliance-analyst",)
COLLECTION = "c5b"


class ScriptedEmbedder(HashingEmbedder):
    """`near` maps a text to (canonical text, cosine): its vector has exactly that cosine with the
    canonical one's."""

    def __init__(self, near: Mapping[str, tuple[str, float]] | None = None) -> None:
        super().__init__()
        self.near = dict(near or {})

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        if text not in self.near:
            return super().embed([text])[0]
        canonical, cosine = self.near[text]
        base, other = super().embed([canonical, "zzz unrelated direction qqq"])
        overlap = sum(a * b for a, b in zip(base, other, strict=True))
        other = [o - overlap * b for o, b in zip(other, base, strict=True)]
        norm = math.sqrt(sum(o * o for o in other))
        sine = math.sqrt(1 - cosine * cosine)
        return [cosine * b + sine * o / norm for b, o in zip(base, other, strict=True)]


class CacheApi:
    def __init__(self, **parts: Any) -> None:
        self.client: TestClient = parts["client"]
        self.identity: LocalJwtIdentity = parts["identity"]
        self.audit: InMemoryAuditLog = parts["audit"]
        self.quota: InMemoryQuotaStore = parts["quota"]
        self.clock: FakeClock = parts["clock"]
        self.providers: FakeProviders = parts["providers"]
        self.ingest: IngestDocument = parts["ingest"]
        self.answers: AnswerQuestion = parts["answers"]
        self.catalog_path: Path = parts["path"]

    @property
    def small(self) -> FakeProvider:
        provider = self.providers.provider("small")
        assert isinstance(provider, FakeProvider)
        return provider

    def calls(self) -> int:
        """Language model calls made so far, by any model."""
        providers = self.providers.providers.values()
        return sum(len(getattr(p, "calls", ())) for p in providers)

    def token(self, subject: str = "ana", roles: Sequence[str] = ("employee",)) -> dict[str, str]:
        jwt = self.identity.issue(subject, list(roles), ttl_seconds=3600)
        return {"Authorization": f"Bearer {jwt}"}

    def ask(self, question: str, *, who: str = "ana", roles: Sequence[str] = ("employee",), **extra: Any) -> Any:  # fmt: skip
        return self.client.post(
            "/v1/answers", json={"question": question, **extra}, headers=self.token(who, roles)
        )

    def stream(self, question: str, *, who: str = "ana", roles: Sequence[str] = ("employee",), **extra: Any) -> list[tuple[str, Any]]:  # fmt: skip
        out: list[tuple[str, Any]] = []
        name = "message"
        with self.client.stream(
            "POST",
            "/v1/answers/stream",
            json={"question": question, **extra},
            headers=self.token(who, roles),
        ) as response:
            assert response.status_code == 200, response.read()
            for line in response.iter_lines():
                if line.startswith("event:"):
                    name = line.removeprefix("event:").strip()
                elif line.startswith("data:"):
                    out.append((name, json.loads(line.removeprefix("data:").strip())))
        return out

    def batch(self, items: Sequence[Mapping[str, Any]], *, who: str = "ana", roles: Sequence[str] = ("employee",)) -> Any:  # fmt: skip
        return self.client.post(
            "/v1/answer-batches", json={"items": list(items)}, headers=self.token(who, roles)
        )

    def used(self, subject: str = "ana") -> int:
        """Tokens counted against the subject's quota in the current window."""
        return self.quota.used(f"tokens:{subject}", window_seconds=3600, now=self.clock.now())

    def add_document(self, uri: str, text: str, domain: str = "identity") -> None:
        metadata = DocumentMetadata("Larkspur", domain, "1")
        self.ingest.execute(SourceDocument(uri, text.encode(), metadata))


def cache_app(
    tmp_path: Path,
    *,
    providers: Mapping[str, LLMProvider] | None = None,
    store: Any = None,
    embedder: HashingEmbedder | None = None,
    threshold: float | None = 0.95,
    access: AccessPolicy = ACCESS,
    prompts: Path = ROOT / "prompts",
    guardrails: Any = None,
    index: InMemoryVectorIndex | None = None,
    documents: Sequence[tuple[str, str, str]] = DOCS,
    answers_options: Mapping[str, Any] | None = None,
    app_options: Mapping[str, Any] | None = None,
    **sections: Any,
) -> CacheApi:
    clock = FakeClock()
    providers = providers or {name: FakeProvider(name) for name in MODELS}
    sections.setdefault("limits", {"tokens": {"amount": 1_000_000, "window_seconds": 3600}})
    path = catalog_file(tmp_path / "models.yaml", **sections)
    audit, quota = InMemoryAuditLog(), InMemoryQuotaStore()
    gateway = ModelGateway(
        catalog=FileModelCatalog(path), providers=FakeProviders(providers), quota=quota,
        metrics=InMemoryMetrics(), clock=clock, audit=audit,
    )  # fmt: skip
    index, embedder = index or InMemoryVectorIndex(), embedder or ScriptedEmbedder()
    ingest = IngestDocument(
        parser=LocalParser(), extractor=RegexEntityExtractor(), embedder=embedder, index=index,
        chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400),
        collection=COLLECTION,
    )  # fmt: skip
    for uri, domain, text in documents:
        ingest.execute(SourceDocument(uri, text.encode(), DocumentMetadata("Larkspur", domain, "1")))
    caching = AnswerCaching(
        store if store is not None else InMemoryAnswerCache(),
        embedder=embedder,
        threshold=threshold,
    )
    answers = AnswerQuestion(
        llm=next(iter(providers.values())), embedder=embedder, index=index,
        reranker=OverlapReranker(), prompts=YamlPromptRegistry(prompts),
        conversations=InMemoryConversationStore(), collection=COLLECTION, sleep=lambda _: None,
        audit=audit, access=access, guardrails=guardrails, cache=caching,
        **(answers_options or {}),
    )  # fmt: skip
    identity = LocalJwtIdentity(SECRET, audience=AUDIENCE, issuer="genai-gateway-local", clock=clock.now)
    app = create_app(
        answers=answers, ingest=ingest, audit=audit, gateway=gateway, identity=identity,
        **(app_options or {}),
    )  # fmt: skip
    return CacheApi(
        client=TestClient(app), identity=identity, audit=audit, quota=quota, clock=clock,
        providers=FakeProviders(providers), ingest=ingest, answers=answers, path=path,
    )  # fmt: skip


def wait_until(condition: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.01)


class MeetingProvider(FakeProvider):
    """Answer calls wait for `parties` of each other (parallel or they fail), and the double records
    how many calls were in flight at once."""

    def __init__(self, model: str, parties: int = 1, pause: float = 0.0) -> None:
        super().__init__(model)
        self.barrier = threading.Barrier(parties, timeout=3) if parties > 1 else None
        self.pause, self.peak, self._running, self._guard = pause, 0, 0, threading.Lock()

    def complete(self, messages: Any, *, system: str, max_tokens: int, temperature: float = 0.0) -> Any:  # fmt: skip
        with self._guard:
            self._running += 1
            self.peak = max(self.peak, self._running)
        try:
            if self.barrier and "knowledge assistant" in system:
                self.barrier.wait()
            time.sleep(self.pause)
            return super().complete(messages, system=system, max_tokens=max_tokens, temperature=temperature)  # fmt: skip
        finally:
            with self._guard:
                self._running -= 1
