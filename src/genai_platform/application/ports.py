"""Ports of the ingestion and answering use cases; adapters live in infrastructure/local, /aws."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from genai_platform.domain.agents import (
    ApprovalDecision,
    ReviewTask,
    RunOutcome,
    Ticket,
    TicketDraft,
)
from genai_platform.domain.answers import Message, PromptTemplate
from genai_platform.domain.cache import CachedAnswer
from genai_platform.domain.documents import Chunk, Entity, SearchHit, SourceDocument
from genai_platform.domain.governance import AuditEvent
from genai_platform.domain.guardrails import GuardResult, PiiSpan
from genai_platform.domain.identity import Principal
from genai_platform.domain.models import Catalog
from genai_platform.domain.routing import ModelMetrics, Route, RouteInfo


class DocumentStore(Protocol):
    """A source of documents. URIs start with f"{name}/": a sync only touches its own documents."""

    name: str

    def list_uris(self) -> list[str]: ...

    def get(self, uri: str) -> SourceDocument:
        """Raise KeyError when the document does not exist."""
        ...


class Parser(Protocol):
    def parse(self, doc: SourceDocument) -> str:
        """Return the document as Markdown text; raise UnsupportedFormatError if it cannot."""
        ...


class EntityExtractor(Protocol):
    def extract(self, text: str) -> list[Entity]: ...


class Embedder(Protocol):
    dimensions: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class VectorIndex(Protocol):
    def upsert(self, collection: str, chunks: Sequence[Chunk]) -> None: ...

    def chunk_hashes(self, collection: str, doc_id: str) -> set[str]: ...

    def doc_ids(self, collection: str) -> set[str]: ...

    def delete(
        self, collection: str, doc_id: str, chunk_hashes: Collection[str] | None = None
    ) -> int:
        """Delete the given chunks of a document (all of them when None); return how many."""
        ...

    def search(self, collection: str, vector: Sequence[float], k: int) -> list[SearchHit]: ...


@runtime_checkable
class MetadataUpdatable(Protocol):
    """Optional VectorIndex capability: rewrite stored chunk metadata without re-embedding."""

    def update_metadata(self, collection: str, chunks: Sequence[Chunk]) -> int:
        """Update metadata and ordinal of the chunks that exist; return how many changed."""
        ...


@runtime_checkable
class Versioned(Protocol):
    """Optional VectorIndex capability: a value that changes with every write to the corpus. Answers
    are cached only over an index that has it."""

    def version(self, collection: str) -> str: ...


class AnswerCache(Protocol):
    """Cached answers, each visible only inside its scope."""

    def get(self, scope: str, key: str) -> CachedAnswer | None: ...

    def nearest(self, scope: str, vector: Sequence[float]) -> tuple[CachedAnswer, float] | None:
        """The entry of the scope whose vector is most similar, with its cosine similarity."""
        ...

    def put(
        self, scope: str, key: str, vector: Sequence[float] | None, entry: CachedAnswer
    ) -> None: ...


@dataclass(frozen=True)
class Job:
    id: str
    payload: Mapping[str, str]
    attempts: int


class JobQueue(Protocol):
    def enqueue(self, payload: Mapping[str, str]) -> str: ...

    def claim(self) -> Job | None:
        """Hand out one job; it stays invisible to other workers until completed or failed."""
        ...

    def complete(self, job: Job) -> None: ...

    def fail(self, job: Job) -> None:
        """Release the job so it can be retried."""
        ...


@runtime_checkable
class KeywordSearchable(Protocol):
    """Optional VectorIndex capability: full-text search, the keyword half of hybrid search."""

    def keyword_search(self, collection: str, query: str, k: int) -> list[SearchHit]: ...


class LLMError(RuntimeError):
    """The model call failed (bad request, throttling, server error)."""


class LLMTimeoutError(LLMError):
    """The model did not answer in time; safe to retry."""


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    stop_reason: str


class LLMProvider(Protocol):
    """Chat model. Messages alternate user/assistant; the system prompt is separate.

    Raise LLMTimeoutError on timeouts and LLMError on any other failure. A `stream` generator that
    stopped at `max_tokens` returns "max_tokens" (the StopIteration value), like
    `Completion.stop_reason`.
    """

    model: str

    def complete(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Completion: ...

    def stream(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Iterator[str]: ...


@runtime_checkable
class Routed(Protocol):
    """Optional LLMProvider capability: the provider was chosen by the gateway and can say how."""

    def info(self) -> RouteInfo: ...


class Reranker(Protocol):
    def rerank(self, query: str, passages: Sequence[str], top_k: int) -> list[tuple[int, float]]:
        """(index into passages, relevance in [0, 1]), best first, at most top_k."""
        ...


class PromptRegistry(Protocol):
    def get(self, name: str, version: str | None = None) -> PromptTemplate:
        """The latest approved version, or the pinned one; KeyError when there is none."""
        ...


class ConversationStore(Protocol):
    def history(self, conversation_id: str, limit: int = 20) -> list[Message]:
        """The last `limit` messages, oldest first."""
        ...

    def append(self, conversation_id: str, messages: Sequence[Message]) -> None: ...


class GuardrailEngine(Protocol):
    """Input and output guardrails of the policy, PII handling and structured-output checks."""

    policy_version: str

    def check_input(self, text: str) -> GuardResult:
        """Block prompt injection, jailbreaks, forbidden topics and toxicity; mask PII."""
        ...

    def check_output(self, text: str, sources: Sequence[str], query: str = "") -> GuardResult:
        """Block ungrounded, toxic or forbidden output; mask PII."""
        ...

    def check_document(self, text: str) -> GuardResult:
        """Flag instructions aimed at the model inside a document (indirect prompt injection)."""
        ...

    def detect_pii(self, text: str) -> list[PiiSpan]: ...

    def redact(self, text: str, mode: str = "anonymize") -> str:
        """anonymize: <ENTITY> placeholders; mask: stars, last 4 characters kept."""
        ...

    def validate(self, payload: object, schema: Mapping[str, Any]) -> list[str]:
        """JSON Schema errors of a structured output; empty when valid."""
        ...


class AuditLog(Protocol):
    def record(self, event: AuditEvent) -> None: ...

    def find(self, subject: str) -> list[AuditEvent]:
        """Events about a subject, oldest first."""
        ...

    def purge(self, before: datetime) -> int:
        """Delete events recorded before the instant; return how many."""
        ...


@runtime_checkable
class Purgeable(Protocol):
    """Optional store capability used by the retention job."""

    def purge(self, before: datetime) -> int: ...


class SqlPermissionError(RuntimeError):
    """The database refused the statement (privilege or read-only transaction)."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


class SqlExecutor(Protocol):
    def query(self, sql: str, max_rows: int = 100) -> tuple[list[str], list[list[object]]]:
        """Run one read-only statement: (columns, rows). Raise SqlPermissionError on refusal."""
        ...


class LegacyError(RuntimeError):
    """The legacy system refused the request or stayed unavailable."""


class LegacyTimeoutError(LegacyError):
    """The legacy system did not answer in time (after retries)."""


class TicketSystem(Protocol):
    def create(self, draft: TicketDraft, idempotency_key: str) -> Ticket:
        """Create a ticket; one key never creates two. Raise LegacyError on failure."""
        ...


class EventPublisher(Protocol):
    def publish(self, event_type: str, detail: Mapping[str, Any]) -> None: ...


class AgentRuntime(Protocol):
    """Runs a compliance review with agents. A run that needs a human decision pauses (status
    AWAITING_APPROVAL) and keeps its state until `resume` or `close`."""

    def start(self, task: ReviewTask) -> RunOutcome: ...

    def resume(self, run_id: str, decisions: Sequence[ApprovalDecision]) -> RunOutcome:
        """Apply the decisions to the pending approvals and continue. KeyError: no such run."""
        ...

    def cancel(self, run_id: str) -> None:
        """Stop a running or paused run; the running `start` or `resume` returns CANCELLED."""
        ...

    def close(self, run_id: str) -> None:
        """Release a paused run that will never be resumed."""
        ...


# --- the gateway: identity, access, usage limits, model choice ---


class AuthenticationError(Exception):
    """The caller could not be identified (no token, bad signature, expired, wrong audience)."""


class IdentityUnavailableError(Exception):
    """The identity provider's keys could not be fetched: not the caller's fault (503, not 401)."""


class AccessDeniedError(Exception):
    """The caller is identified but its roles do not allow the model, document or table."""

    def __init__(self, message: str, *, kind: str, resource: str) -> None:
        super().__init__(message)
        self.kind, self.resource = kind, resource  # kind: model | document | table


class UsageLimitError(Exception):
    """A per-user limit is spent; `retry_after` is the seconds until its window ends."""

    def __init__(self, message: str, *, retry_after: int, kind: str) -> None:
        super().__init__(message)
        self.retry_after, self.kind = retry_after, kind  # kind: tokens | requests | concurrency


class QuotaExceededError(UsageLimitError):
    """The token quota of the window is spent."""


class RateLimitedError(UsageLimitError):
    """Too many requests in the window."""


class ConcurrencyLimitError(UsageLimitError):
    """Too much work already in progress."""


class UnknownModelError(LookupError):
    """The request names a model that is not in the catalog."""


class IdentityProvider(Protocol):
    def authenticate(self, token: str) -> Principal:
        """The verified principal of a bearer token; raise AuthenticationError otherwise."""
        ...


class TokenIssuer(Protocol):
    """Optional capability of a local identity provider: development tokens (never on AWS)."""

    def issue(self, subject: str, roles: Sequence[str], *, ttl_seconds: int) -> str: ...


class Clock(Protocol):
    def now(self) -> float:
        """Seconds since the epoch: usage windows and token expiry."""
        ...

    def monotonic(self) -> float:
        """Seconds that never go back: breaker windows and latency."""
        ...

    def sleep(self, seconds: float) -> None: ...


class ModelCatalog(Protocol):
    def current(self) -> Catalog:
        """The catalog in force. A source that changed is picked up here, without a restart; one
        that became invalid is ignored and the last valid catalog stays."""
        ...


class ProviderRegistry(Protocol):
    def provider(self, model: str) -> LLMProvider:
        """The chat provider that serves a catalog model."""
        ...


class QuotaStore(Protocol):
    """Fixed-window counters per key (the gateway keeps one per user and kind)."""

    def add(self, key: str, amount: int, *, window_seconds: int, now: float) -> int:
        """Add to the counter of the window that contains `now`; return that window's total."""
        ...

    def used(self, key: str, *, window_seconds: int, now: float) -> int: ...


class MetricsStore(Protocol):
    """What was measured about each model; the metric router reads it and the dashboards (slice 6)
    will too."""

    def record(
        self,
        model: str,
        *,
        latency_ms: float,
        ok: bool,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None: ...

    def snapshot(self) -> Mapping[str, ModelMetrics]: ...


@dataclass(frozen=True)
class RouteRequest:
    text: str
    allowed: tuple[str, ...]  # catalog models the caller's roles may use, in catalog order


class ModelRouter(Protocol):
    def route(
        self, catalog: Catalog, request: RouteRequest, metrics: Mapping[str, ModelMetrics]
    ) -> Route: ...
