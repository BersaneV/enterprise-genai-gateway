"""The compliance review use cases: start a review, list the approvals waiting for a human, decide
each exactly once, cancel, and let forgotten approvals expire.

shortcut: reviews live in process memory (like the API's upload and job registries), so a restart
loses them and replicas do not share them; the audit log keeps the permanent record. Move the
records to the database when the API runs more than one replica.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from genai_platform.application.ports import AccessDeniedError, AgentRuntime, AuditLog
from genai_platform.domain.agents import (
    ApprovalDecision,
    ApprovalRequest,
    Limits,
    ReviewTask,
    RunOutcome,
    RunStatus,
    StopReason,
    ToolCall,
)
from genai_platform.domain.governance import AuditEvent
from genai_platform.domain.identity import Principal


class UnknownReview(KeyError):  # noqa: N818
    pass


class UnknownApproval(KeyError):  # noqa: N818
    pass


class ApprovalAlreadyDecided(RuntimeError):  # noqa: N818
    pass


@dataclass(frozen=True)
class ApprovalRecord:
    id: str
    review_id: str
    agent: str
    tool: str
    arguments: dict[str, object]
    reason: str
    requested_at: float
    status: str = "pending"  # pending | approved | denied | expired | cancelled
    decided_by: str = ""
    note: str = ""


@dataclass(frozen=True)
class ReviewRecord:
    id: str
    question: str
    status: RunStatus
    created_at: datetime
    requester: str = ""
    session_id: str = ""
    mode: str = "supervisor"
    limits: Limits = field(default_factory=Limits)
    roles: tuple[str, ...] = ()
    stop_reason: StopReason | None = None
    answer: str = ""
    error: str = ""
    trail: tuple[ToolCall, ...] = ()
    approvals: tuple[ApprovalRecord, ...] = ()


class ReviewService:
    def __init__(
        self,
        *,
        runtime: AgentRuntime,
        audit: AuditLog,
        approvers: frozenset[str] = frozenset(),
        approval_ttl_seconds: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._runtime, self._audit, self._ttl, self._clock = (
            runtime,
            audit,
            approval_ttl_seconds,
            clock,
        )
        self._approvers = approvers
        self._reviews: dict[str, ReviewRecord] = {}
        self._lock = threading.RLock()

    # --- reviews ---

    def create(  # noqa: PLR0913 - keyword-only description of a review
        self,
        question: str,
        *,
        requester: str = "",
        limits: Limits | None = None,
        mode: str = "supervisor",
        session_id: str | None = None,
        roles: tuple[str, ...] = (),
    ) -> ReviewRecord:
        review_id = uuid.uuid4().hex
        record = ReviewRecord(
            review_id, question, RunStatus.RUNNING, datetime.now(UTC), requester,
            session_id or review_id, mode, limits or Limits(), roles,
        )  # fmt: skip
        with self._lock:
            self._reviews[review_id] = record
        return record

    def run(self, review_id: str) -> ReviewRecord:
        """Execute the review until it finishes, stops or pauses for an approval."""
        review = self.get(review_id)
        if review.status is RunStatus.CANCELLED:
            self._runtime.close(review_id)  # start() will never come: drop the runtime's marker
            return review  # cancelled before it began: nothing may run
        self._audit.record(
            AuditEvent(
                "review_started",
                review_id,
                detail={
                    "question": review.question,
                    "requester": review.requester,
                    "mode": review.mode,
                },
            )
        )
        task = ReviewTask(
            review_id, review.session_id, review.question, review.limits, review.mode, review.roles
        )
        return self._execute(review_id, lambda: self._runtime.start(task))

    def _allowed(self, review: ReviewRecord, who: Principal | None) -> bool:
        return (
            who is None
            or (bool(who.roles) and who.subject == review.requester)
            or bool(who.roles & self._approvers)
        )

    def _authorize(self, review: ReviewRecord, who: Principal | None) -> None:
        if who is not None and not self._allowed(review, who):
            message = "Not permitted to access this review"
            detail = {"kind": "review", "resource": review.id, "roles": sorted(who.roles)}
            self._audit.record(AuditEvent("access_denied", who.subject, message, detail))
            raise AccessDeniedError(message, kind="review", resource=review.id)

    def get(self, review_id: str, who: Principal | None = None) -> ReviewRecord:
        self._expire()
        with self._lock:
            if review_id not in self._reviews:
                raise UnknownReview(review_id)
            review = self._reviews[review_id]
            self._authorize(review, who)
            return review

    def cancel(self, review_id: str, who: Principal | None = None) -> ReviewRecord:
        review = self.get(review_id, who)
        if review.status in {RunStatus.RUNNING, RunStatus.AWAITING_APPROVAL}:
            self._runtime.cancel(review_id)  # a finished review has no run to stop or to refuse
        with self._lock:
            approvals = tuple(
                replace(a, status="cancelled") if a.status == "pending" else a
                for a in review.approvals
            )
            current = self._reviews[review_id]
            if current.status in {RunStatus.RUNNING, RunStatus.AWAITING_APPROVAL}:
                current = replace(
                    current, status=RunStatus.CANCELLED, stop_reason=StopReason.CANCELLED,
                    approvals=approvals,
                )  # fmt: skip
                self._reviews[review_id] = current
        self._audit.record(AuditEvent("review_cancelled", review_id))
        return current

    # --- approvals ---

    def pending_approvals(self, who: Principal | None = None) -> list[ApprovalRecord]:
        self._expire()
        with self._lock:
            return [
                a
                for r in self._reviews.values()
                if self._allowed(r, who)
                for a in r.approvals
                if a.status == "pending"
            ]

    def claim(
        self,
        approval_id: str,
        *,
        approved: bool,
        decided_by: str,
        note: str = "",
        who: Principal | None = None,
    ) -> tuple[str, ApprovalDecision]:
        """Record the decision (once, atomically); the caller then resumes the review."""
        self._expire()
        with self._lock:
            for review in self._reviews.values():
                for approval in review.approvals:
                    if approval.id != approval_id:
                        continue
                    self._authorize(review, who)
                    if approval.status != "pending":
                        raise ApprovalAlreadyDecided(f"{approval_id} is already {approval.status}")
                    status = "approved" if approved else "denied"
                    self._update_approval(
                        review.id, approval_id, status=status, decided_by=decided_by, note=note
                    )
                    self._reviews[review.id] = replace(
                        self._reviews[review.id], status=RunStatus.RUNNING
                    )
                    self._audit.record(
                        AuditEvent(
                            "approval_decided",
                            review.id,
                            note,
                            {
                                "approval_id": approval_id,
                                "tool": approval.tool,
                                "decision": status,
                                "decided_by": decided_by,
                            },
                        )
                    )
                    return review.id, ApprovalDecision(approval_id, approved, decided_by, note)
        raise UnknownApproval(approval_id)

    def resume(self, review_id: str, decision: ApprovalDecision) -> ReviewRecord:
        return self._execute(review_id, lambda: self._runtime.resume(review_id, [decision]))

    def decide(
        self, approval_id: str, *, approved: bool, decided_by: str, note: str = ""
    ) -> ReviewRecord:
        review_id, decision = self.claim(
            approval_id, approved=approved, decided_by=decided_by, note=note
        )
        return self.resume(review_id, decision)

    # --- internals ---

    def _execute(self, review_id: str, work: Callable[[], RunOutcome]) -> ReviewRecord:
        try:
            outcome = work()
        except Exception as error:  # the review fails; the API must not
            with self._lock:
                current = self._reviews[review_id]
                if current.status is RunStatus.CANCELLED:
                    return current  # a cancel that raced the failure stands
                self._reviews[review_id] = replace(
                    current, status=RunStatus.FAILED, stop_reason=StopReason.ERROR,
                    error=f"{type(error).__name__}: {error}",
                )  # fmt: skip
                return self._reviews[review_id]
        with self._lock:
            current = self._reviews[review_id]
            if current.status is RunStatus.CANCELLED:
                return current  # cancelled while it ran: that decision stands
            known = {a.id for a in current.approvals}
            new = tuple(
                self._record_of(review_id, a) for a in outcome.approvals if a.id not in known
            )
            updated = replace(
                current,
                status=outcome.status,
                stop_reason=outcome.stop_reason,
                answer=outcome.answer,
                error=outcome.error,
                trail=outcome.trail,
                approvals=current.approvals + new,
            )
            self._reviews[review_id] = updated
            return updated

    def _record_of(self, review_id: str, request: ApprovalRequest) -> ApprovalRecord:
        return ApprovalRecord(
            request.id, review_id, request.agent, request.tool, dict(request.arguments),
            request.reason, self._clock(),
        )  # fmt: skip

    def _update_approval(self, review_id: str, approval_id: str, **changes: Any) -> None:
        review = self._reviews[review_id]
        self._reviews[review_id] = replace(
            review,
            approvals=tuple(
                replace(a, **changes) if a.id == approval_id else a for a in review.approvals
            ),
        )

    def _expire(self) -> None:
        now, stale = self._clock(), []
        with self._lock:
            for review in self._reviews.values():
                if review.status is not RunStatus.AWAITING_APPROVAL:
                    continue
                if any(
                    a.status == "pending" and now - a.requested_at > self._ttl
                    for a in review.approvals
                ):
                    stale.append(review.id)
            for review_id in stale:
                review = self._reviews[review_id]
                self._reviews[review_id] = replace(
                    review,
                    status=RunStatus.DENIED,
                    stop_reason=StopReason.DENIED,
                    error="approval expired: nobody decided in time",
                    approvals=tuple(
                        replace(a, status="expired") if a.status == "pending" else a
                        for a in review.approvals
                    ),
                )  # fmt: skip
        for review_id in stale:
            self._runtime.close(review_id)
            self._audit.record(AuditEvent("approval_expired", review_id, "nobody decided in time"))
