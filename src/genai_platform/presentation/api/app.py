"""FastAPI app: the composition root injects the use cases; this module only maps HTTP to them.

POST /v1/answers            synchronous answer
POST /v1/answers/stream     server-sent events: plan, sources, token..., done (or error)
POST /v1/answer-jobs        asynchronous answer: 202 + job id; GET /v1/answer-jobs/{id} for status
POST /v1/documents          upload a document: 202 + id; GET /v1/documents/{id} for status
GET  /v1/answers/{id}/lineage   answer -> passages -> documents -> versions, prompt, model, policy
POST /v1/sql-answers        text-to-SQL over the allowlisted tables, as a read-only database role
POST /v1/reviews            start a compliance review by agents; GET /v1/reviews/{id}: status, trail
GET  /v1/approvals          what waits for a human; POST .../{id}/decision approves or denies
POST /v1/webhooks/legacy    signed events from the legacy system
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent

from genai_platform.application.governance import AnswerWithSql, SqlRejectedError
from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.ports import AuditLog, EventPublisher, LLMError, LLMTimeoutError
from genai_platform.application.rag import (
    AnswerQuestion,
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
from genai_platform.domain.answers import confidence_label
from genai_platform.domain.documents import (
    DocumentMetadata,
    QuarantinedDocumentError,
    SourceDocument,
)
from genai_platform.presentation.api.schemas import (
    AnswerOut,
    ApprovalOut,
    AskRequest,
    CitationOut,
    DecisionRequest,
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


REVIEW_ERRORS: dict[int | str, dict[str, object]] = {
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
) -> FastAPI:
    app = FastAPI(
        title="Enterprise GenAI Gateway",
        version="0.2.0",
        summary="Grounded answers with citations over the indexed corpus.",
    )
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="api-work")
    review_pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="review")
    jobs: _Registry[JobOut] = _Registry()
    documents: _Registry[DocumentOut] = _Registry()

    @app.exception_handler(LLMTimeoutError)
    def _timeout(_: Request, error: LLMTimeoutError) -> JSONResponse:
        return JSONResponse({"detail": f"model timed out after retries: {error}"}, status_code=504)

    @app.exception_handler(LLMError)
    def _failed(_: Request, error: LLMError) -> JSONResponse:
        return JSONResponse({"detail": f"model failed: {error}"}, status_code=502)

    def _answer(request: AskRequest) -> AnswerOut:
        cid = request.conversation_id or _new_id()
        answer = answers.execute(request.question, cid, request.max_tokens)
        return AnswerOut.of(answer, cid, answers.model)

    @app.get("/healthz", include_in_schema=False)
    def health() -> dict[str, str]:
        return {"status": "ok", "model": answers.model}

    @app.post("/v1/answers", responses=ERRORS, tags=["answers"])
    def answer(request: AskRequest) -> AnswerOut:
        """Answer synchronously from the indexed documents, with citations."""
        return _answer(request)

    @app.post("/v1/answers/stream", response_class=EventSourceResponse, tags=["answers"])
    def stream(request: AskRequest) -> Iterator[ServerSentEvent]:
        """Server-sent events: `plan`, `sources`, one `token` per chunk, then `done` with the full
        answer (same body as the synchronous route). Failures end the stream with `error`."""
        cid = request.conversation_id or _new_id()
        try:
            for event in answers.stream(request.question, cid, request.max_tokens):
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
                        yield ServerSentEvent(
                            event="done", data=AnswerOut.of(final, cid, answers.model)
                        )
        except LLMTimeoutError as error:
            yield ServerSentEvent(event="error", data=ErrorOut(detail=f"model timed out: {error}"))
        except LLMError as error:
            yield ServerSentEvent(event="error", data=ErrorOut(detail=f"model failed: {error}"))
        except Exception as error:  # the response has started: a status code is no longer possible
            log.exception("answer stream failed")
            detail = f"internal error ({type(error).__name__}); the answer was not completed"
            yield ServerSentEvent(event="error", data=ErrorOut(detail=detail))

    def _run(key: str, work: Callable[[], AnswerOut]) -> None:
        jobs.put(key, JobOut(id=key, status="running"))
        try:
            jobs.put(key, JobOut(id=key, status="succeeded", result=work()))
        except Exception as error:
            jobs.put(key, JobOut(id=key, status="failed", error=f"{type(error).__name__}: {error}"))

    @app.post("/v1/answer-jobs", status_code=202, tags=["answers"])
    def submit(request: AskRequest) -> JobOut:
        """Queue an answer; poll `GET /v1/answer-jobs/{job_id}` until it succeeds or fails."""
        key = _new_id()
        job = jobs.put(key, JobOut(id=key, status="queued"))
        pool.submit(_run, job.id, lambda: _answer(request))
        return job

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
        responses={422: {"model": ErrorOut}, 503: {"model": ErrorOut}},
        tags=["governance"],
    )
    def sql_answer(request: SqlRequest) -> SqlAnswerOut:
        """Deterministic answers: the model writes one SELECT over the allowlisted tables and it
        runs as a database role that can only read them. Refusals are audited (422)."""
        if sql is None:
            raise HTTPException(503, "text-to-SQL is not configured")
        try:
            return SqlAnswerOut.of(sql.execute(request.question))
        except SqlRejectedError as error:
            raise HTTPException(422, f"{error.reason} (answer_id {error.answer_id})") from error

    def _reviews() -> ReviewService:
        if reviews is None:
            raise HTTPException(503, "compliance reviews are not configured")
        return reviews

    @app.post("/v1/reviews", status_code=202, responses=REVIEW_ERRORS, tags=["reviews"])
    def start_review(request: ReviewRequest) -> ReviewOut:
        """Start a compliance review by the agents. It runs in the background and may pause for a
        human approval (`awaiting_approval`); poll `GET /v1/reviews/{id}`."""
        service = _reviews()
        limits = Limits(**request.limits.model_dump()) if request.limits else None
        record = service.create(
            request.question, requester=request.requester, limits=limits, mode=request.mode
        )
        review_pool.submit(service.run, record.id)
        return ReviewOut.of(record)

    @app.get("/v1/reviews/{review_id}", responses=REVIEW_ERRORS, tags=["reviews"])
    def read_review(review_id: str) -> ReviewOut:
        """Status, answer, the tool trail (agent, tool, arguments, outcome) and the approvals."""
        try:
            return ReviewOut.of(_reviews().get(review_id))
        except UnknownReview as error:
            raise HTTPException(404, f"no review {review_id}") from error

    @app.post("/v1/reviews/{review_id}/cancel", responses=REVIEW_ERRORS, tags=["reviews"])
    def cancel_review(review_id: str) -> ReviewOut:
        try:
            return ReviewOut.of(_reviews().cancel(review_id))
        except UnknownReview as error:
            raise HTTPException(404, f"no review {review_id}") from error

    @app.get("/v1/approvals", responses=REVIEW_ERRORS, tags=["reviews"])
    def pending_approvals() -> list[ApprovalOut]:
        """What the agents want to do and wait for a human to allow."""
        return [ApprovalOut.of(a) for a in _reviews().pending_approvals()]

    @app.post(
        "/v1/approvals/{approval_id}/decision",
        status_code=202,
        responses=REVIEW_ERRORS,
        tags=["reviews"],
    )
    def decide(approval_id: str, request: DecisionRequest) -> ReviewOut:
        """Approve or deny once. The review resumes in the background; a second decision is a 409.
        `decided_by` is audited as given: production authentication is out of scope."""
        service = _reviews()
        try:
            review_id, decision = service.claim(
                approval_id, approved=request.decision == "approve", decided_by=request.decided_by,
                note=request.note,
            )  # fmt: skip
        except UnknownApproval as error:
            raise HTTPException(404, f"no approval {approval_id}") from error
        except ApprovalAlreadyDecided as error:
            raise HTTPException(409, str(error)) from error
        review_pool.submit(service.resume, review_id, decision)
        return ReviewOut.of(service.get(review_id))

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
