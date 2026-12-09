"""Request and response contracts of the HTTP API (Pydantic v2); mapped from domain objects here."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from genai_platform.application.governance import SqlAnswer
from genai_platform.domain.answers import (
    Answer,
    Citation,
    QueryPlan,
    confidence_label,
    estimate_tokens,
)
from genai_platform.domain.governance import AuditEvent
from genai_platform.domain.guardrails import Finding

MAX_INPUT_TOKENS = (
    1000  # question budget; context and history have their own budget in the use case
)
MAX_OUTPUT_TOKENS = 1024

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
ConversationId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Question = Field(examples=["Who do we notify within one hour of a SEV-1 breach?"])
    conversation_id: ConversationId | None = Field(
        default=None, description="Continue a conversation; a new one is created when omitted."
    )
    max_tokens: int = Field(
        default=512, ge=16, le=MAX_OUTPUT_TOKENS, description="Answer length cap."
    )

    @field_validator("question")
    @classmethod
    def _within_token_limit(cls, question: str) -> str:
        if estimate_tokens(question) > MAX_INPUT_TOKENS:
            raise ValueError(f"question exceeds the {MAX_INPUT_TOKENS}-token input limit")
        return question


class CitationOut(BaseModel):
    number: int
    doc_id: str
    text: str = Field(description="The retrieved passage, verbatim.")
    parent_text: str | None = Field(description="Wider context around the passage, if indexed.")
    score: float = Field(ge=0, le=1, description="Rerank relevance.")
    cited: bool = Field(
        description="Sent to the model as context (fit in the token budget); [number] markers in"
        " the answer show which passages it used."
    )
    metadata: dict[str, str]

    @classmethod
    def of(cls, c: Citation) -> CitationOut:
        return cls(number=c.number, doc_id=c.doc_id, text=c.text, parent_text=c.parent_text,
                   score=c.score, cited=c.cited, metadata=dict(c.metadata))  # fmt: skip


class PlanOut(BaseModel):
    original: str
    rewritten: str
    expansions: list[str]
    sub_questions: list[str]

    @classmethod
    def of(cls, p: QueryPlan) -> PlanOut:
        return cls(original=p.original, rewritten=p.rewritten, expansions=list(p.expansions),
                   sub_questions=list(p.sub_questions))  # fmt: skip


class SourcesOut(BaseModel):
    citations: list[CitationOut]
    confidence: float
    confidence_label: Literal["low", "medium", "high"]
    grounded: bool


class TokenOut(BaseModel):
    text: str


class FindingOut(BaseModel):
    kind: str = Field(description="prompt_injection, forbidden_topic, toxicity, pii or ungrounded.")
    detail: str = Field(description="The rule, entity type or detector that fired.")
    score: float

    @classmethod
    def of(cls, f: Finding) -> FindingOut:
        return cls(kind=f.kind, detail=f.detail, score=f.score)


class AnswerOut(BaseModel):
    answer_id: str = Field(description="Key of the audit record; GET .../{answer_id}/lineage.")
    question: str = Field(description="The question as sent to the model, PII masked.")
    blocked: bool = Field(description="A guardrail stopped the request; `answer` says why.")
    findings: list[FindingOut] = Field(description="What the guardrails found (and masked).")
    answer: str
    grounded: bool = Field(description="False when no indexed passage supports an answer.")
    clarification: bool = Field(description="The answer is a clarifying question.")
    confidence: float = Field(ge=0, le=1)
    confidence_label: Literal["low", "medium", "high"]
    citations: list[CitationOut]
    plan: PlanOut = Field(description="How the question was rewritten, expanded and decomposed.")
    prompt: str = Field(description="Governed prompt template used, name@version.")
    conversation_id: str
    model: str

    @classmethod
    def of(cls, a: Answer, conversation_id: str, model: str) -> AnswerOut:
        return cls(
            answer_id=a.id,
            question=a.question,
            blocked=a.blocked,
            findings=[FindingOut.of(f) for f in a.findings],
            answer=a.text,
            grounded=a.grounded,
            clarification=a.clarification,
            confidence=a.confidence,
            confidence_label=confidence_label(a.confidence),  # type: ignore[arg-type]
            citations=[CitationOut.of(c) for c in a.citations],
            plan=PlanOut.of(a.plan),
            prompt=a.prompt,
            conversation_id=conversation_id,
            model=model,
        )


class JobOut(BaseModel):
    id: str
    status: Literal["queued", "running", "succeeded", "failed"]
    result: AnswerOut | None = None
    error: str | None = None


class DocumentOut(BaseModel):
    id: str
    filename: str
    doc_id: str
    status: Literal["queued", "processing", "indexed", "quarantined", "failed"]
    chunks: int = 0
    error: str | None = None


class ErrorOut(BaseModel):
    detail: str


class LineageLinkOut(BaseModel):
    number: int
    doc_id: str
    version: str
    content_hash: str = Field(description="SHA-256 of the document version that was indexed.")
    chunk_hash: str = Field(description="SHA-256 of the passage (and its parent) as indexed.")
    passage: str = Field(description="The cited passage, PII masked.")


class AuditEventOut(BaseModel):
    kind: str
    reason: str
    at: datetime | None


class LineageOut(BaseModel):
    """answer -> cited passage -> document -> version, with the prompt, model and policy used."""

    answer_id: str
    created_at: datetime | None
    question: str
    prompt: str
    model: str
    policy: str
    grounded: bool
    blocked: bool
    links: list[LineageLinkOut]
    findings: list[FindingOut]
    events: list[AuditEventOut]

    @classmethod
    def of(cls, answer_id: str, events: Sequence[AuditEvent]) -> LineageOut | None:
        record = next((e for e in events if e.kind == "answer"), None)
        if record is None:
            return None
        d = record.detail
        return cls(
            answer_id=answer_id,
            created_at=record.at,
            question=str(d.get("question", "")),
            prompt=str(d.get("prompt", "")),
            model=str(d.get("model", "")),
            policy=str(d.get("policy", "")),
            grounded=bool(d.get("grounded")),
            blocked=bool(d.get("blocked")),
            links=[LineageLinkOut(**link) for link in d.get("links", [])],
            findings=[FindingOut(**f) for f in d.get("findings", [])],
            events=[AuditEventOut(kind=e.kind, reason=e.reason, at=e.at) for e in events],
        )


class SqlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Question = Field(examples=["Which records does People Operations own?"])


class SqlAnswerOut(BaseModel):
    answer_id: str
    question: str = Field(description="The question as sent to the model, PII masked.")
    sql: str = Field(description="The generated SELECT, run as the read-only database role.")
    columns: list[str]
    rows: list[list[Any]]

    @classmethod
    def of(cls, a: SqlAnswer) -> SqlAnswerOut:
        return cls(answer_id=a.id, question=a.question, sql=a.sql, columns=a.columns, rows=a.rows)
