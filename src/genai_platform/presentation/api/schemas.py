"""Request and response contracts of the HTTP API (Pydantic v2); mapped from domain objects here."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from genai_platform.application.governance import SqlAnswer
from genai_platform.application.reviews import ApprovalRecord, ReviewRecord
from genai_platform.domain.answers import (
    Answer,
    Citation,
    QueryPlan,
    confidence_label,
    estimate_tokens,
)
from genai_platform.domain.governance import AuditEvent
from genai_platform.domain.guardrails import Finding
from genai_platform.domain.routing import RouteInfo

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
    model: str | None = Field(
        default=None,
        max_length=100,
        description="Ask for a catalog model by name (403 if your roles may not use it); omitted,"
        " the gateway routes by the catalog's strategy.",
    )
    documents: list[Annotated[str, StringConstraints(min_length=1, max_length=300)]] | None = Field(
        default=None,
        max_length=10,
        description="Limit the answer to these document ids (403 if your roles may not read one).",
    )

    @field_validator("question")
    @classmethod
    def _within_token_limit(cls, question: str) -> str:
        if estimate_tokens(question) > MAX_INPUT_TOKENS:
            raise ValueError(f"question exceeds the {MAX_INPUT_TOKENS}-token input limit")
        return question


class DevLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)


class DevTokenOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - the scheme name, not a password
    subject: str
    roles: list[str]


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


class RouteOut(BaseModel):
    selected: str = Field(description="The model the router chose to start with.")
    strategy: Literal["static", "content", "metric", "explicit"]
    reason: str = Field(description="Why the router chose it, in words.")
    complexity: float | None = Field(description="Complexity score (content routing only).")
    cascade: list[str] = Field(description="Models it would try next, in order.")
    fallbacks: list[str] = Field(description="Models actually tried after the selected one.")

    @classmethod
    def of(cls, r: RouteInfo) -> RouteOut:
        return cls(selected=r.selected, strategy=r.strategy,  # type: ignore[arg-type]
                   reason=r.reason, complexity=r.complexity, cascade=list(r.cascade),
                   fallbacks=list(r.fallbacks))  # fmt: skip


class UsageOut(BaseModel):
    """Tokens of this request; all zero when no language model was called (a cache hit)."""

    estimated_prompt_tokens: int = Field(description="Answer prompt, estimated before the call.")
    input_tokens: int = Field(description="Every model call: reported, or estimated for a stream.")
    output_tokens: int


class CacheOut(BaseModel):
    kind: Literal["exact", "semantic"]
    similarity: float = Field(description="Cosine similarity; 1.0 for the same question.")
    model: str = Field(description="The model that wrote the answer, for an earlier request.")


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
    model: str = Field(
        description="The model that answered (after any fallback); on a cache hit, the model that"
        " wrote the stored answer: no model ran for this request."
    )
    route: RouteOut | None = Field(
        default=None,
        description="How the gateway chose the model; absent without a gateway or on a cache hit.",
    )
    cache: CacheOut | None = Field(default=None, description="Set when served from the cache.")
    usage: UsageOut
    truncated: bool = Field(description="The answer was cut at the response size limit.")

    @classmethod
    def of(
        cls, a: Answer, conversation_id: str, model: str, route: RouteInfo | None = None
    ) -> AnswerOut:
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
            model=a.cache.model if a.cache else model,
            route=RouteOut.of(route) if route and not a.cache else None,
            cache=CacheOut(**asdict(a.cache)) if a.cache else None,
            usage=UsageOut(**asdict(a.usage)),
            truncated=a.truncated,
        )


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AskRequest] = Field(min_length=1, max_length=100)

    @field_validator("items")
    @classmethod
    def _one_item_per_conversation(cls, items: list[AskRequest]) -> list[AskRequest]:
        """Items run in parallel: two turns of one conversation would not see each other."""
        named = [i.conversation_id for i in items if i.conversation_id is not None]
        if len(named) != len(set(named)):
            raise ValueError("a batch takes at most one item per conversation_id")
        return items


class BatchItemOut(BaseModel):
    index: int
    status: int = Field(description="The HTTP status the item would have had on its own.")
    result: AnswerOut | None = None
    error: str | None = None
    retry_after: int | None = Field(default=None, description="Seconds, for a 429.")


class BatchOut(BaseModel):
    items: list[BatchItemOut]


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
    cached: bool = Field(description="Served from the cache: no model ran for this answer.")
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
            cached=bool(d.get("cache")),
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


# --- compliance reviews ---


ENFORCED = {
    "supervisor": {"turns", "total_tokens", "timeout_seconds"},
    "graph": {"nodes", "timeout_seconds"},
    "swarm": {"nodes", "handoffs", "timeout_seconds"},
}


class LimitsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turns: int = Field(default=12, ge=1, le=50, description="Model turns of the whole request.")
    total_tokens: int = Field(default=40_000, ge=1_000, le=200_000)
    timeout_seconds: float = Field(default=300.0, ge=1, le=900)
    nodes: int = Field(default=6, ge=1, le=20, description="Graph nodes or swarm iterations.")
    handoffs: int = Field(default=6, ge=1, le=20, description="Swarm handoffs.")


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: Question = Field(examples=["Does the password standard meet control AC-7?"])
    mode: Literal["supervisor", "graph", "swarm"] = "supervisor"
    limits: LimitsIn | None = Field(
        default=None,
        description="Only limits the mode enforces may be set: supervisor turns, total_tokens and "
        "timeout_seconds; graph nodes and timeout_seconds (checked between nodes); swarm nodes, "
        "handoffs and timeout_seconds (between nodes, and each node is bounded by it).",
    )
    requester: str = Field(default="", max_length=100)

    @model_validator(mode="after")
    def _only_enforced_limits(self) -> ReviewRequest:
        if self.limits is None:
            return self
        unused = self.limits.model_fields_set - ENFORCED[self.mode]
        if unused:
            raise ValueError(f"limits {sorted(unused)} are not enforced in {self.mode} mode")
        return self


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "deny"]
    decided_by: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    note: str = Field(default="", max_length=500)


class ToolCallOut(BaseModel):
    agent: str
    tool: str
    arguments: dict[str, Any]
    status: Literal["running", "ok", "error", "blocked", "denied"]
    output: str


class ApprovalOut(BaseModel):
    id: str
    review_id: str
    agent: str
    tool: str
    arguments: dict[str, Any]
    reason: str
    status: Literal["pending", "approved", "denied", "expired", "cancelled"]
    decided_by: str | None = None

    @classmethod
    def of(cls, a: ApprovalRecord) -> ApprovalOut:
        return cls(
            id=a.id, review_id=a.review_id, agent=a.agent, tool=a.tool, arguments=a.arguments,
            reason=a.reason, status=a.status,  # type: ignore[arg-type]
            decided_by=a.decided_by or None,
        )  # fmt: skip


class ReviewOut(BaseModel):
    id: str
    question: str
    status: Literal[
        "running", "awaiting_approval", "completed", "stopped", "denied", "cancelled", "failed"
    ]
    stop_reason: str | None
    answer: str
    error: str
    trail: list[ToolCallOut]
    approvals: list[ApprovalOut]
    created_at: datetime

    @classmethod
    def of(cls, r: ReviewRecord) -> ReviewOut:
        return cls(
            id=r.id, question=r.question, status=r.status.value,
            stop_reason=r.stop_reason.value if r.stop_reason else None, answer=r.answer,
            error=r.error, created_at=r.created_at,
            trail=[
                ToolCallOut(
                    agent=t.agent, tool=t.tool, arguments=dict(t.arguments),
                    status=t.status, output=t.output,  # type: ignore[arg-type]
                )
                for t in r.trail
            ],
            approvals=[ApprovalOut.of(a) for a in r.approvals],
        )  # fmt: skip


class WebhookAccepted(BaseModel):
    accepted: bool = True
