"""FastAPI app: the composition root injects the use cases; this module only maps HTTP to them.

POST /v1/answers            synchronous answer
POST /v1/answers/stream     server-sent events: plan, sources, token..., done (or error)
POST /v1/answer-jobs        asynchronous answer: 202 + job id; GET /v1/answer-jobs/{id} for status
POST /v1/documents          upload a document: 202 + id; GET /v1/documents/{id} for status
GET  /v1/answers/{id}/lineage   answer -> passages -> documents -> versions, prompt, model, policy
POST /v1/sql-answers        text-to-SQL over the allowlisted tables, as a read-only database role
"""

from __future__ import annotations

import hashlib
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
from genai_platform.application.ports import AuditLog, LLMError, LLMTimeoutError
from genai_platform.application.rag import (
    AnswerQuestion,
    DoneEvent,
    PlanEvent,
    SourcesEvent,
    TokenEvent,
)
from genai_platform.domain.answers import confidence_label
from genai_platform.domain.documents import (
    DocumentMetadata,
    QuarantinedDocumentError,
    SourceDocument,
)
from genai_platform.presentation.api.schemas import (
    AnswerOut,
    AskRequest,
    CitationOut,
    DocumentOut,
    ErrorOut,
    JobOut,
    LineageOut,
    PlanOut,
    SourcesOut,
    SqlAnswerOut,
    SqlRequest,
    TokenOut,
)

UPLOAD_FORMATS = {".md", ".markdown", ".txt", ".html", ".htm", ".csv", ".pdf", ".docx", ".png",
                  ".jpg", ".jpeg", ".mp3", ".wav"}  # fmt: skip
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
log = logging.getLogger(__name__)
ERRORS: dict[int | str, dict[str, object]] = {
    502: {"model": ErrorOut, "description": "The model failed."},
    504: {"model": ErrorOut, "description": "The model timed out after retries."},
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


def create_app(  # noqa: PLR0915 - one closure per route
    *,
    answers: AnswerQuestion,
    ingest: IngestDocument,
    audit: AuditLog | None = None,
    sql: AnswerWithSql | None = None,
    workers: int = 4,
) -> FastAPI:
    app = FastAPI(
        title="Enterprise GenAI Gateway",
        version="0.2.0",
        summary="Grounded answers with citations over the indexed corpus.",
    )
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="api-work")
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

    return app
