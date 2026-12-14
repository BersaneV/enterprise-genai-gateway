"""The vocabulary of the agents: why a run stopped, its limits, the vote of a model ensemble, the
approval token a human decision turns into, and the ticket that goes to the legacy system. No IO."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

SEVERITIES = ("low", "medium", "high")
APPROVAL_FIELD = "approval_token"
MODES = ("supervisor", "graph", "swarm")
MAX_TITLE = 200


class StopReason(StrEnum):
    END_TURN = "end_turn"
    LIMIT_TURNS = "limit_turns"
    LIMIT_TOKENS = "limit_tokens"
    LIMIT_TIME = "limit_time"
    LIMIT_NODES = "limit_nodes"
    LIMIT_HANDOFFS = "limit_handoffs"
    CANCELLED = "cancelled"
    INTERRUPT = "interrupt"  # paused: a human has to decide
    DENIED = "denied"
    BLOCKED = "blocked"  # the request itself broke the content policy
    ERROR = "error"


class RunStatus(StrEnum):
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    STOPPED = "stopped"  # a limit was reached or the request was blocked
    DENIED = "denied"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True)
class Limits:
    """Boundaries of one run. `turns` and `total_tokens` apply to every model call of the request
    (the agents-as-tools share them); `nodes` and `handoffs` to a graph and a swarm."""

    turns: int = 12
    total_tokens: int = 40_000
    timeout_seconds: float = 300.0
    nodes: int = 6
    handoffs: int = 6


@dataclass(frozen=True)
class ToolCall:
    agent: str
    tool: str
    arguments: Mapping[str, Any]
    status: str  # ok | error | blocked | denied
    output: str = ""


@dataclass(frozen=True)
class ApprovalRequest:
    id: str
    run_id: str
    agent: str
    tool: str
    arguments: Mapping[str, Any]
    reason: str = ""


@dataclass(frozen=True)
class ApprovalDecision:
    approval_id: str
    approved: bool
    decided_by: str = ""
    note: str = ""


@dataclass(frozen=True)
class ReviewTask:
    run_id: str
    session_id: str
    question: str
    limits: Limits = field(default_factory=Limits)
    mode: str = "supervisor"
    roles: tuple[str, ...] = ()  # the caller's roles: agents never read more than the caller


@dataclass(frozen=True)
class RunOutcome:
    status: RunStatus
    stop_reason: StopReason
    answer: str = ""
    approvals: tuple[ApprovalRequest, ...] = ()
    trail: tuple[ToolCall, ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0
    error: str = ""


# --- the ensemble ---


class Label(StrEnum):
    """Compliance verdicts, least to most severe: a tie goes to the more severe one."""

    COMPLIANT = "compliant"
    NEEDS_REVIEW = "needs_review"
    NON_COMPLIANT = "non_compliant"


_SEVERITY = {label: rank for rank, label in enumerate(Label)}


@dataclass(frozen=True)
class Vote:
    voter: str
    label: Label | None  # None: the model failed or answered outside the schema (abstained)
    confidence: float = 1.0
    rationale: str = ""


@dataclass(frozen=True)
class Verdict:
    label: Label
    votes: tuple[Vote, ...]
    agreement: float  # share of the valid votes that chose the winner
    unanimous: bool


def tally(votes: Sequence[Vote]) -> Verdict:
    """Majority of the valid votes; a tie goes to the most severe label; no valid vote means a human
    has to look (needs_review, agreement 0)."""
    valid = [v.label for v in votes if v.label is not None]
    if not valid:
        return Verdict(Label.NEEDS_REVIEW, tuple(votes), 0.0, False)
    counts = Counter(valid)
    top = max(counts.values())
    label = max((lb for lb, n in counts.items() if n == top), key=_SEVERITY.__getitem__)
    return Verdict(label, tuple(votes), counts[label] / len(valid), len(counts) == 1)


# --- approvals and signatures ---


def _canonical(arguments: Mapping[str, Any]) -> bytes:
    cleaned = {k: v for k, v in arguments.items() if k != APPROVAL_FIELD}
    return json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _mac(secret: bytes, approval_id: str, tool: str, arguments: Mapping[str, Any]) -> str:
    message = b"\x00".join([approval_id.encode(), tool.encode(), _canonical(arguments)])
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def approval_token(secret: bytes, approval_id: str, tool: str, arguments: Mapping[str, Any]) -> str:
    """`<approval id>.<HMAC>`: binds a human approval to one tool and the exact arguments."""
    return f"{approval_id}.{_mac(secret, approval_id, tool, arguments)}"


def verify_approval_token(
    secret: bytes, token: str, tool: str, arguments: Mapping[str, Any]
) -> bool:
    approval_id, _, mac = token.partition(".")
    if not approval_id or not mac:
        return False
    return hmac.compare_digest(mac, _mac(secret, approval_id, tool, arguments))


def approval_id_of(token: str) -> str:
    return token.partition(".")[0]


def webhook_signature(secret: bytes, body: bytes) -> str:
    return "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()


def verify_webhook_signature(secret: bytes, body: bytes, signature: str) -> bool:
    return bool(signature) and hmac.compare_digest(webhook_signature(secret, body), signature)


# --- access ---


@dataclass(frozen=True)
class AccessPolicy:
    """Which document domains each role may read, and which domain each database table belongs to
    (so a SQL answer is held to the same rule as a passage). An unknown role or table gets nothing
    (fail closed)."""

    roles: Mapping[str, frozenset[str]]
    tables: Mapping[str, str] = field(default_factory=dict)
    approvers: frozenset[str] = frozenset()

    def allows(self, role: str, domain: str) -> bool:
        return domain in self.roles.get(role, frozenset())

    def allows_any(self, roles: Collection[str], domain: str) -> bool:
        """True when at least one of the roles may read the domain."""
        return any(self.allows(role, domain) for role in roles)

    def allows_table(self, roles: Collection[str], table: str) -> bool:
        domain = self.tables.get(table.lower())
        return domain is not None and self.allows_any(roles, domain)

    def domains(self, role: str) -> Collection[str]:
        return self.roles.get(role, frozenset())


# --- the legacy ticket ---


@dataclass(frozen=True)
class TicketDraft:
    title: str
    description: str
    severity: str

    def __post_init__(self) -> None:
        if not self.title.strip() or len(self.title) > MAX_TITLE:
            raise ValueError("ticket title must have 1 to 200 characters")
        if self.severity not in SEVERITIES:
            raise ValueError(f"ticket severity must be one of {SEVERITIES}, got {self.severity!r}")


@dataclass(frozen=True)
class Ticket:
    id: str
    title: str
    description: str
    severity: str
    status: str
