"""FastAPI app: the composition root injects the use cases; this module only maps HTTP to them.

POST /v1/answers            synchronous answer
POST /v1/answers/stream     server-sent events: plan, sources, token..., done (or error)
POST /v1/answer-jobs        asynchronous answer: 202 + job id; GET /v1/answer-jobs/{id} for status
POST /v1/answer-batches     several questions answered in parallel, one status per item
POST /v1/documents          upload a document: 202 + id; GET /v1/documents/{id} for status
GET  /v1/answers/{id}/lineage   answer -> passages -> documents -> versions, prompt, model, policy
POST /v1/sql-answers        text-to-SQL over the allowlisted tables, as a read-only database role
POST /v1/reviews            start a compliance review by agents; GET /v1/reviews/{id}: status, trail
GET  /v1/approvals          what waits for a human; POST .../{id}/decision approves or denies
POST /v1/webhooks/legacy    signed events from the legacy system
POST /v1/auth/dev-token     a development token for a listed local user (ENV=local only)

Every /v1 route except the webhook and the dev-token one needs `Authorization: Bearer <JWT>` when
the app is built with an identity provider (401 otherwise). With a gateway the answer routes also
pass RBAC (403), the rate limit and the token quota (429), and say which model answered and why.
The answer routes share one concurrency limit (429 when it is full).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from functools import partial
from itertools import chain
from pathlib import PurePosixPath
from typing import Annotated, NamedTuple

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from starlette.types import ASGIApp, Receive, Scope, Send

from genai_platform.application.concurrency import ConcurrencyLimit
from genai_platform.application.gateway import ModelGateway, RoutedCall
from genai_platform.application.governance import AnswerWithSql, SqlRejectedError
from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.ports import (
    AccessDeniedError,
    AuditLog,
    AuthenticationError,
    EventPublisher,
    IdentityProvider,
    IdentityUnavailableError,
    LLMError,
    LLMTimeoutError,
    TokenIssuer,
    UnknownModelError,
    UsageLimitError,
)
from genai_platform.application.rag import (
    AnswerEvent,
    AnswerQuestion,
    Caller,
    DoneEvent,
    PlanEvent,
    SourcesEvent,
    TokenEvent,
)
from genai_platform.application.reviews import (
    ApprovalAlreadyDecided,
    ReviewService,
    UnknownApproval,
    UnknownReview,
)
from genai_platform.domain.agents import Limits, verify_webhook_signature
from genai_platform.domain.answers import PromptTooLargeError, confidence_label
from genai_platform.domain.documents import (
    DocumentMetadata,
    QuarantinedDocumentError,
    SourceDocument,
)
from genai_platform.domain.governance import AuditEvent
from genai_platform.domain.identity import Principal
from genai_platform.domain.models import CatalogError
from genai_platform.presentation.api.schemas import (
    AnswerOut,
    ApprovalOut,
    AskRequest,
    BatchItemOut,
    BatchOut,
    BatchRequest,
    CitationOut,
    DecisionRequest,
    DevLoginRequest,
    DevTokenOut,
    DocumentOut,
    ErrorOut,
    JobOut,
    LineageOut,
    PlanOut,
    ReviewOut,
    ReviewRequest,
    SourcesOut,
    SqlAnswerOut,
    SqlRequest,
    TokenOut,
    WebhookAccepted,
)

UPLOAD_FORMATS = {".md", ".markdown", ".txt", ".html", ".htm", ".csv", ".pdf", ".docx", ".png",
                  ".jpg", ".jpeg", ".mp3", ".wav"}  # fmt: skip
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
log = logging.getLogger(__name__)
ERRORS: dict[int | str, dict[str, object]] = {
    502: {"model": ErrorOut, "description": "The model failed."},
    504: {"model": ErrorOut, "description": "The model timed out after retries."},
}


ACCESS_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorOut, "description": "No valid bearer token."},
    403: {"model": ErrorOut, "description": "Your roles may not use that model or document."},
    422: {"model": ErrorOut, "description": "Invalid request, or a model not in the catalog."},
    429: {
        "model": ErrorOut,
        "description": "Rate limit or token quota spent, or too much in progress; see Retry-After.",
    },
    503: {"model": ErrorOut, "description": "The model catalog could not be loaded."},
}

REVIEW_ERRORS: dict[int | str, dict[str, object]] = {
    403: {"model": ErrorOut, "description": "Review access denied."},
    404: {"model": ErrorOut, "description": "No such review or approval."},
    409: {"model": ErrorOut, "description": "The approval was already decided."},
    503: {"model": ErrorOut, "description": "Compliance reviews are not configured."},
}
WEBHOOK_ERRORS: dict[int | str, dict[str, object]] = {
    400: {"model": ErrorOut, "description": "Not a JSON event."},
    401: {"model": ErrorOut, "description": "Missing or invalid signature."},
    503: {"model": ErrorOut, "description": "Webhooks are not configured."},
}


def _new_id() -> str:
    return uuid.uuid4().hex


class _Registry[T]:
    """Thread-safe status records for background work.

    shortcut: in process memory, so jobs and upload statuses are lost on restart and not shared
    between API replicas; move to the database (or SQS + DynamoDB) when running more than one.
    """

    def __init__(self) -> None:
        self._items: dict[str, T] = {}
        self._lock = threading.Lock()

    def put(self, key: str, item: T) -> T:
        with self._lock:
            self._items[key] = item
        return item

    def get(self, key: str) -> T | None:
        with self._lock:
            return self._items.get(key)


# Routes a caller reaches without a bearer token: liveness, the API docs, the legacy webhook (it is
# HMAC-signed instead) and the development login (itself only mounted for ENV=local).
OPEN_PATHS = ("/healthz", "/docs", "/redoc", "/openapi.json", "/v1/webhooks/", "/v1/auth/")


class Admission(NamedTuple):
    caller: Caller
    call: RoutedCall | None


class _Slot:
    """One unit of the concurrency limit, held for a request until its response is sent."""

    def __init__(self, limit: ConcurrencyLimit) -> None:
        self._limit, self._held = limit, limit.take()

    def keep(self) -> Callable[[], None]:
        """Hand the slot to background work, which must call what is returned when it ends."""
        held, self._held = self._held, 0
        return partial(self._limit.give, held)

    def release(self) -> None:
        self.keep()()


def answer_slot(http: Request) -> Iterator[_Slot]:
    """Taken before admission, so refused work costs no rate limit and no quota. FastAPI runs the
    end of this dependency after the response is sent, streamed ones included."""
    slot = _Slot(http.app.state.limit)
    try:
        yield slot
    finally:
        slot.release()


Slot = Annotated[_Slot, Depends(answer_slot)]


def _admission(
    request: AskRequest, gateway: ModelGateway | None, who: Principal | None
) -> Admission:
    """RBAC, rate limit, token quota and routing, before any model is called."""
    if who is None:
        return Admission(Caller(), None)
    call = gateway.open(who, request.question, model=request.model) if gateway else None
    documents = tuple(request.documents or ())
    variant = call.variant if call else ""
    return Admission(Caller(who.subject, who.roles, call, documents, variant), call)


def admit(request: AskRequest, http: Request, who: Who, _: Slot) -> Admission:
    """A dependency, so a refusal is an HTTP status even for the streaming route."""
    return _admission(request, http.app.state.gateway, who)


Admitted = Annotated[Admission, Depends(admit)]


def _item_failure(index: int, error: Exception) -> BatchItemOut:
    """One failed item of a batch, with the status it would have had as a single request."""
    statuses: tuple[tuple[type[Exception] | tuple[type[Exception], ...], int, str], ...] = (
        (AccessDeniedError, 403, ""),
        (UsageLimitError, 429, ""),
        ((UnknownModelError, PromptTooLargeError), 422, ""),
        (CatalogError, 503, "model catalog unavailable: "),
        (LLMTimeoutError, 504, "model timed out after retries: "),
        (LLMError, 502, "model failed: "),
    )
    for kind, status, prefix in statuses:
        if isinstance(error, kind):
            wait = error.retry_after if isinstance(error, UsageLimitError) else None
            return BatchItemOut(
                index=index, status=status, error=f"{prefix}{error}", retry_after=wait
            )
    log.error("batch item %s failed", index, exc_info=error)
    detail = f"internal error ({type(error).__name__}); the item was not answered"
    return BatchItemOut(index=index, status=500, error=detail)


class StreamStart(NamedTuple):
    admission: Admission
    cid: str
    first: AnswerEvent | None
    rest: Iterator[AnswerEvent]
    failure: Exception | None = None  # anything but a refusal: reported inside the stream


def start_stream(request: AskRequest, http: Request, admitted: Admitted) -> StreamStart:
    """Run the use case up to its first event (the plan) before the response starts: that is where
    retrieval, and with it the document RBAC, happens, so a refusal is a 403 like in the sync
    route, not an `error` event inside a 200 stream. Any other failure keeps ending the stream with
    an `error` event, as before."""
    answers: AnswerQuestion = http.app.state.answers
    cid = request.conversation_id or _new_id()
    events = answers.stream(request.question, cid, request.max_tokens, admitted.caller)
    try:
        first = next(events)
    except (AccessDeniedError, PromptTooLargeError):
        if admitted.call:
            admitted.call.close()
        raise
    except Exception as error:
        return StreamStart(admitted, cid, None, events, error)
    return StreamStart(admitted, cid, first, events)


Started = Annotated[StreamStart, Depends(start_stream)]


class _Authenticate:
    """Pure ASGI middleware (no buffering, so server-sent events still stream): verifies the bearer
    token of every protected request and leaves the Principal in `request.state`."""

    def __init__(self, app: ASGIApp, identity: IdentityProvider) -> None:
        self.app, self.identity = app, identity

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or any(path.startswith(p) for p in OPEN_PATHS):
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        scheme, _, token = headers.get("authorization", "").partition(" ")
        try:
            if scheme.lower() != "bearer" or not token.strip():
                raise AuthenticationError("a bearer token is required: Authorization: Bearer <JWT>")
            principal = await run_in_threadpool(self.identity.authenticate, token.strip())
        except IdentityUnavailableError as error:
            body = {"detail": f"identity provider unavailable: {error}"}
            await JSONResponse(body, status_code=503, headers={"Retry-After": "30"})(
                scope, receive, send
            )
            return
        except AuthenticationError as error:
            response = JSONResponse(
                {"detail": str(error)}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
            )
            await response(scope, receive, send)
            return
        scope.setdefault("state", {})["principal"] = principal
        await self.app(scope, receive, send)


def current_principal(request: Request) -> Principal | None:
    return getattr(request.state, "principal", None)


Who = Annotated[Principal | None, Depends(current_principal)]


def create_app(  # noqa: PLR0913, PLR0915 - one closure per route
    *,
    answers: AnswerQuestion,
    ingest: IngestDocument,
    audit: AuditLog | None = None,
    sql: AnswerWithSql | None = None,
    reviews: ReviewService | None = None,
    events: EventPublisher | None = None,
    webhook_secret: bytes | None = None,
    workers: int = 4,
    gateway: ModelGateway | None = None,
    identity: IdentityProvider | None = None,
    issuer: TokenIssuer | None = None,
    dev_users: Mapping[str, Sequence[str]] | None = None,
    max_concurrent_answers: int = 16,
    max_batch_items: int = 16,
) -> FastAPI:
    if gateway is not None and identity is None:
        raise ValueError("a gateway meters and authorises per user: it needs an identity provider")
    app = FastAPI(
        title="Enterprise GenAI Gateway",
        version="0.2.0",
        summary="Grounded answers with citations over the indexed corpus.",
    )
    app.state.gateway = gateway
    app.state.answers = answers
    limit = app.state.limit = ConcurrencyLimit(max_concurrent_answers)
    if identity is not None:
        app.add_middleware(_Authenticate, identity=identity)
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="api-work")
    review_pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="review")
    jobs: _Registry[JobOut] = _Registry()
    documents: _Registry[DocumentOut] = _Registry()

    @app.exception_handler(AccessDeniedError)
    def _denied(_: Request, error: AccessDeniedError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=403)

    @app.exception_handler(UsageLimitError)
    def _limited(_: Request, error: UsageLimitError) -> JSONResponse:
        headers = {"Retry-After": str(error.retry_after)}
        return JSONResponse({"detail": str(error)}, status_code=429, headers=headers)

    @app.exception_handler(CatalogError)
    def _no_catalog(_: Request, error: CatalogError) -> JSONResponse:
        return JSONResponse({"detail": f"model catalog unavailable: {error}"}, status_code=503)

    @app.exception_handler(UnknownModelError)
    def _unknown_model(_: Request, error: UnknownModelError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(PromptTooLargeError)
    def _too_large(_: Request, error: PromptTooLargeError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=422)

    @app.exception_handler(LLMTimeoutError)
    def _timeout(_: Request, error: LLMTimeoutError) -> JSONResponse:
        return JSONResponse({"detail": f"model timed out after retries: {error}"}, status_code=504)

    @app.exception_handler(LLMError)
    def _failed(_: Request, error: LLMError) -> JSONResponse:
        return JSONResponse({"detail": f"model failed: {error}"}, status_code=502)

    def _answer(request: AskRequest, caller: Caller, call: RoutedCall | None) -> AnswerOut:
        cid = request.conversation_id or _new_id()
        try:
            answer = answers.execute(request.question, cid, request.max_tokens, caller)
            return AnswerOut.of(
                answer, cid, call.model if call else answers.model, call.info() if call else None
            )
        finally:
            if call:
                call.close()

    @app.get("/healthz", include_in_schema=False)
    def health() -> dict[str, str]:
        return {"status": "ok", "model": answers.model}

    @app.post("/v1/answers", responses=ERRORS | ACCESS_ERRORS, tags=["answers"])
    def answer(request: AskRequest, admitted: Admitted) -> AnswerOut:
        """Answer synchronously from the indexed documents, with citations."""
        return _answer(request, *admitted)

    @app.post(
        "/v1/answers/stream",
        response_class=EventSourceResponse,
        responses=ACCESS_ERRORS,
        tags=["answers"],
    )
    def stream(request: AskRequest, started: Started) -> Iterator[ServerSentEvent]:
        """Server-sent events: `plan`, `sources`, one `token` per chunk, then `done` with the full
        answer (same body as the synchronous route). Failures end the stream with `error`;
        a refusal (401, 403, 422, 429) is a status code, because it comes before the stream."""
        call, cid = started.admission.call, started.cid
        try:
            if started.failure is not None:
                raise started.failure
            for event in chain([started.first], started.rest):
                match event:
                    case PlanEvent(plan):
                        yield ServerSentEvent(event="plan", data=PlanOut.of(plan))
                    case SourcesEvent(citations, confidence, grounded):
                        data = SourcesOut(
                            citations=[CitationOut.of(c) for c in citations],
                            confidence=confidence,
                            confidence_label=confidence_label(confidence),  # type: ignore[arg-type]
                            grounded=grounded,
                        )
                        yield ServerSentEvent(event="sources", data=data)
                    case TokenEvent(text):
                        yield ServerSentEvent(event="token", data=TokenOut(text=text))
                    case DoneEvent(final):
                        model = call.model if call else answers.model
                        route = call.info() if call else None
                        yield ServerSentEvent(
                            event="done", data=AnswerOut.of(final, cid, model, route)
                        )
        except LLMTimeoutError as error:
            yield ServerSentEvent(event="error", data=ErrorOut(detail=f"model timed out: {error}"))
        except LLMError as error:
            yield ServerSentEvent(event="error", data=ErrorOut(detail=f"model failed: {error}"))
        except Exception as error:  # the response has started: a status code is no longer possible
            log.exception("answer stream failed")
            detail = f"internal error ({type(error).__name__}); the answer was not completed"
            yield ServerSentEvent(event="error", data=ErrorOut(detail=detail))
        finally:
            if call:
                call.close()

    def _run(key: str, work: Callable[[], AnswerOut], done: Callable[[], None]) -> None:
        jobs.put(key, JobOut(id=key, status="running"))
        try:
            jobs.put(key, JobOut(id=key, status="succeeded", result=work()))
        except Exception as error:
            jobs.put(key, JobOut(id=key, status="failed", error=f"{type(error).__name__}: {error}"))
        finally:
            done()

    @app.post("/v1/answer-jobs", status_code=202, responses=ACCESS_ERRORS, tags=["answers"])
    def submit(request: AskRequest, admitted: Admitted, slot: Slot) -> JobOut:
        """Queue an answer; poll `GET /v1/answer-jobs/{job_id}` until it succeeds or fails. The
        caller is admitted now (403, 429), so a refusal never turns into a failed job. The job
        holds its concurrency slot until it ends."""
        key = _new_id()
        job = jobs.put(key, JobOut(id=key, status="queued"))
        pool.submit(_run, job.id, lambda: _answer(request, *admitted), slot.keep())
        return job

    @app.post("/v1/answer-batches", responses=ACCESS_ERRORS, tags=["answers"])
    def batch(request: BatchRequest, who: Who) -> BatchOut:
        """Answer several questions in parallel. Each item is admitted like a request of its own
        (RBAC, rate limit, token quota) and gets its own status; the batch runs as many at once as
        the concurrency limit leaves free, and admits the next item, in order, when one of them
        can start. A `conversation_id` may appear in one item only."""
        if len(request.items) > max_batch_items:
            raise HTTPException(422, f"a batch takes at most {max_batch_items} items")
        workers = limit.take(len(request.items))
        try:

            def run(index: int, admission: Admission) -> BatchItemOut:
                try:
                    result = _answer(request.items[index], *admission)
                    return BatchItemOut(index=index, status=200, result=result)
                except Exception as error:
                    return _item_failure(index, error)

            total = len(request.items)
            done: dict[int, BatchItemOut] = {}
            running: set[Future[BatchItemOut]] = set()
            with ThreadPoolExecutor(max_workers=total, thread_name_prefix="batch") as parallel:
                following = 0
                while following < total or running:
                    # Admit (in order: who gets the last of a quota) only what can start now: an
                    # item waiting for a slot must not hold quota an earlier one will release.
                    ready: list[tuple[int, Admission]] = []
                    while following < total and len(running) + len(ready) < workers:
                        try:
                            item = request.items[following]
                            ready.append((following, _admission(item, gateway, who)))
                        except Exception as error:
                            done[following] = _item_failure(following, error)
                        following += 1
                    running |= {parallel.submit(run, *admitted) for admitted in ready}
                    if running:
                        finished, running = wait(running, return_when=FIRST_COMPLETED)
                        done |= {f.result().index: f.result() for f in finished}
            return BatchOut(items=[done[index] for index in range(total)])
        finally:
            limit.give(workers)

    @app.get("/v1/answer-jobs/{job_id}", responses={404: {"model": ErrorOut}}, tags=["answers"])
    def job_status(job_id: str) -> JobOut:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, f"no job {job_id}")
        return job

    def _index(record: DocumentOut, doc: SourceDocument) -> None:
        documents.put(record.id, record.model_copy(update={"status": "processing"}))
        try:
            report = ingest.execute(doc)
            done = {"status": "indexed", "chunks": report.chunks}
        except QuarantinedDocumentError as error:
            done = {"status": "quarantined", "error": error.reason}
        except Exception as error:
            done = {"status": "failed", "error": f"{type(error).__name__}: {error}"}
        documents.put(record.id, record.model_copy(update=done))

    @app.post(
        "/v1/documents",
        status_code=202,
        responses={413: {"model": ErrorOut}, 415: {"model": ErrorOut}, 422: {"model": ErrorOut}},
        tags=["documents"],
    )
    async def upload(file: UploadFile) -> DocumentOut:
        """Upload one document; it is parsed, chunked, embedded and indexed in the background."""
        name = re.sub(r"[^A-Za-z0-9._-]", "_", PurePosixPath(file.filename or "").name)[-120:]
        suffix = PurePosixPath(name).suffix.lower()
        if suffix not in UPLOAD_FORMATS:
            raise HTTPException(
                415, f"unsupported format {suffix or '(none)'}; use {sorted(UPLOAD_FORMATS)}"
            )
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"file larger than {MAX_UPLOAD_BYTES} bytes")
        if not data.strip():
            raise HTTPException(422, "empty file")
        doc_id = f"uploads/{name}"
        version = hashlib.sha256(data).hexdigest()[:12]
        doc = SourceDocument(doc_id, data, DocumentMetadata("upload", "uploads", version))
        key = _new_id()
        record = documents.put(
            key, DocumentOut(id=key, filename=name, doc_id=doc_id, status="queued")
        )
        pool.submit(_index, record, doc)
        return record

    @app.get(
        "/v1/documents/{document_id}", responses={404: {"model": ErrorOut}}, tags=["documents"]
    )
    def document_status(document_id: str) -> DocumentOut:
        record = documents.get(document_id)
        if record is None:
            raise HTTPException(404, f"no document {document_id}")
        return record

    @app.get(
        "/v1/answers/{answer_id}/lineage",
        responses={404: {"model": ErrorOut}},
        tags=["governance"],
    )
    def lineage(answer_id: str) -> LineageOut:
        """Which passages of which document versions an answer cited, with the prompt version,
        model and guardrail policy used, and the audit events about it."""
        found = LineageOut.of(answer_id, audit.find(answer_id)) if audit else None
        if found is None:
            raise HTTPException(404, f"no answer {answer_id}")
        return found

    @app.post(
        "/v1/sql-answers",
        responses={
            403: {"model": ErrorOut, "description": "Your roles may not read a table it needs."},
            422: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
        tags=["governance"],
    )
    def sql_answer(request: SqlRequest, who: Who) -> SqlAnswerOut:
        """Deterministic answers: the model writes one SELECT over the allowlisted tables and it
        runs as a database role that can only read them, and only the tables your roles may read
        (403). Refusals are audited (422, 403)."""
        if sql is None:
            raise HTTPException(503, "text-to-SQL is not configured")
        try:
            roles, subject = (who.roles, who.subject) if who else (None, "")
            return SqlAnswerOut.of(sql.execute(request.question, roles=roles, subject=subject))
        except SqlRejectedError as error:
            raise HTTPException(422, f"{error.reason} (answer_id {error.answer_id})") from error

    def _reviews() -> ReviewService:
        if reviews is None:
            raise HTTPException(503, "compliance reviews are not configured")
        return reviews

    @app.post("/v1/reviews", status_code=202, responses=REVIEW_ERRORS, tags=["reviews"])
    def start_review(request: ReviewRequest, who: Who) -> ReviewOut:
        """Start a compliance review by the agents. It runs in the background and may pause for a
        human approval (`awaiting_approval`); poll `GET /v1/reviews/{id}`."""
        service = _reviews()
        limits = Limits(**request.limits.model_dump()) if request.limits else None
        requester = who.subject if who else request.requester  # a verified name beats a typed one
        roles = tuple(sorted(who.roles)) if who else ()
        if who is not None and not roles:  # the agents would have nothing to act with
            message = f"a review needs a role; {who.subject!r} has none"
            if audit:
                detail = {"kind": "review", "resource": "/v1/reviews", "roles": []}
                audit.record(AuditEvent("access_denied", who.subject, message, detail))
            raise AccessDeniedError(message, kind="review", resource="/v1/reviews")
        record = service.create(
            request.question, requester=requester, limits=limits, mode=request.mode, roles=roles
        )
        review_pool.submit(service.run, record.id)
        return ReviewOut.of(record)

    @app.get("/v1/reviews/{review_id}", responses=REVIEW_ERRORS, tags=["reviews"])
    def read_review(review_id: str, who: Who) -> ReviewOut:
        """Status, answer, the tool trail (agent, tool, arguments, outcome) and the approvals."""
        try:
            return ReviewOut.of(_reviews().get(review_id, who))
        except UnknownReview as error:
            raise HTTPException(404, f"no review {review_id}") from error

    @app.post("/v1/reviews/{review_id}/cancel", responses=REVIEW_ERRORS, tags=["reviews"])
    def cancel_review(review_id: str, who: Who) -> ReviewOut:
        try:
            return ReviewOut.of(_reviews().cancel(review_id, who))
        except UnknownReview as error:
            raise HTTPException(404, f"no review {review_id}") from error

    @app.get("/v1/approvals", responses=REVIEW_ERRORS, tags=["reviews"])
    def pending_approvals(who: Who) -> list[ApprovalOut]:
        """What the agents want to do and wait for a human to allow."""
        return [ApprovalOut.of(a) for a in _reviews().pending_approvals(who)]

    @app.post(
        "/v1/approvals/{approval_id}/decision",
        status_code=202,
        responses=REVIEW_ERRORS,
        tags=["reviews"],
    )
    def decide(approval_id: str, request: DecisionRequest, who: Who) -> ReviewOut:
        """Approve or deny once. The review resumes in the background; a second decision is a 409.
        `decided_by` is the authenticated subject when the API has an identity provider, else it is
        audited as given."""
        service = _reviews()
        try:
            review_id, decision = service.claim(
                approval_id, approved=request.decision == "approve",
                decided_by=who.subject if who else request.decided_by, note=request.note, who=who,
            )  # fmt: skip
        except UnknownApproval as error:
            raise HTTPException(404, f"no approval {approval_id}") from error
        except ApprovalAlreadyDecided as error:
            raise HTTPException(409, str(error)) from error
        review_pool.submit(service.resume, review_id, decision)
        return ReviewOut.of(service.get(review_id))

    if issuer is not None and dev_users is not None:

        @app.get("/v1/auth/dev-users", tags=["auth"])
        def dev_user_list() -> dict[str, list[str]]:
            """The local development users and their roles (a route of ENV=local only)."""
            return {name: list(roles) for name, roles in dev_users.items()}

        @app.post("/v1/auth/dev-token", responses={404: {"model": ErrorOut}}, tags=["auth"])
        def dev_token(request: DevLoginRequest) -> DevTokenOut:
            """A one-hour token for a listed development user (production: Cognito)."""
            if request.username not in dev_users:
                raise HTTPException(404, f"no development user {request.username!r}")
            roles = list(dev_users[request.username])
            token = issuer.issue(request.username, roles, ttl_seconds=3600)
            return DevTokenOut(access_token=token, subject=request.username, roles=roles)

    @app.post("/v1/webhooks/legacy", status_code=202, responses=WEBHOOK_ERRORS, tags=["events"])
    async def legacy_webhook(request: Request) -> WebhookAccepted:
        """Events pushed by the legacy system, HMAC-signed (`X-Legacy-Signature: sha256=...`)."""
        if events is None or webhook_secret is None:
            raise HTTPException(503, "legacy webhooks are not configured")
        body = await request.body()
        if not verify_webhook_signature(
            webhook_secret, body, request.headers.get("x-legacy-signature", "")
        ):
            raise HTTPException(401, "invalid signature")
        try:
            payload = json.loads(body)
            event_type = str(payload["type"])
            detail = {k: v for k, v in payload.items() if k != "type"}
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise HTTPException(400, "the event must be a JSON object with a type") from error
        events.publish(event_type, detail)
        return WebhookAccepted()

    return app
