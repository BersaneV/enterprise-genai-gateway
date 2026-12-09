"""Deterministic doubles and harness of the slice 4 oracle (frozen at the oracle commit).

* ScriptedModel: a Strands model that plays a fixed sequence of replies and tool calls.
* bedrock_wire: the same script spoken as a real Bedrock ConverseStream response on the wire.
* serve: any ASGI app on a free local port (the MCP servers and the legacy mock).
* build_stack: everything the agent scenarios need, wired with in-memory ports.
"""

from __future__ import annotations

import asyncio
import copy
import json
import socket
import struct
import threading
import time
import zlib
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import uvicorn
from strands.models.model import Model

from genai_platform.application.ports import Completion
from genai_platform.domain.agents import (
    ApprovalDecision,
    ApprovalRequest,
    ReviewTask,
    RunOutcome,
    RunStatus,
    StopReason,
    ToolCall,
)
from genai_platform.domain.answers import Message
from genai_platform.domain.documents import Chunk, chunk_hash
from genai_platform.infrastructure.local.guardrails import LocalGuardrailEngine

ROOT = Path(__file__).resolve().parents[1]
SECRET = b"oracle-approval-secret"
_ENGINE: list[LocalGuardrailEngine] = []


def engine() -> LocalGuardrailEngine:
    """The real guardrails (classifier, embeddings, Presidio), loaded once per test session."""
    if not _ENGINE:
        _ENGINE.append(LocalGuardrailEngine.from_policy(ROOT / "policies/guardrails.yaml"))
    return _ENGINE[0]


@dataclass(frozen=True)
class Say:
    text: str
    delay: float = 0.0  # seconds spent streaming before the reply is complete


@dataclass(frozen=True)
class Call:
    tool: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    delay: float = 0.0


Step = Say | Call


def _stream_events(step: Step, n: int, usage: tuple[int, int]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [{"messageStart": {"role": "assistant"}}]
    if isinstance(step, Say):
        events += [
            {"contentBlockStart": {"start": {}}},
            {"contentBlockDelta": {"delta": {"text": step.text}}},
            {"contentBlockStop": {}},
            {"messageStop": {"stopReason": "end_turn"}},
        ]
    else:
        events += [
            {"contentBlockStart": {"start": {"toolUse": {"name": step.tool, "toolUseId": f"tu{n}"}}}},
            {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(step.arguments)}}}},
            {"contentBlockStop": {}},
            {"messageStop": {"stopReason": "tool_use"}},
        ]
    total = usage[0] + usage[1]
    events.append({"metadata": {"usage": {"inputTokens": usage[0], "outputTokens": usage[1], "totalTokens": total}, "metrics": {"latencyMs": 1}}})
    return events


class ScriptedModel(Model):
    """Plays `steps` one model call at a time; `repeat_last` loops the last step forever (limit tests)."""

    def __init__(self, steps: Sequence[Step], *, repeat_last: bool = False, usage: tuple[int, int] = (10, 5)) -> None:
        self.steps, self.repeat_last, self.usage = list(steps), repeat_last, usage
        self.calls: list[list[Any]] = []  # the messages the model saw, per call
        self._lock = threading.Lock()

    def update_config(self, **model_config: Any) -> None:
        pass

    def get_config(self) -> Any:
        return {"model_id": "scripted"}

    async def structured_output(self, output_model: Any, prompt: Any, system_prompt: str | None = None, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        raise NotImplementedError
        yield {}

    async def stream(self, messages: Any, tool_specs: Any = None, system_prompt: str | None = None, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        with self._lock:
            self.calls.append(copy.deepcopy(messages))
            n = len(self.calls)
            if not self.steps:
                raise AssertionError("the model script is exhausted: the agent called the model more often than scripted")
            step = self.steps[0] if self.repeat_last and len(self.steps) == 1 else self.steps.pop(0)
        events = _stream_events(step, n, self.usage)
        for event in events[:1]:
            yield event
        if step.delay:  # a slow model: tick while "generating", so a cancellation lands mid-stream
            yield {"contentBlockStart": {"start": {}}}
            for _ in range(max(1, int(step.delay / 0.05))):
                await asyncio.sleep(0.05)
                yield {"contentBlockDelta": {"delta": {"text": "."}}}
            yield {"contentBlockStop": {}}
        for event in events[1:]:
            yield event


# --- Bedrock ConverseStream on the wire ------------------------------------------------------------------


def _frame(event_type: str, payload: Mapping[str, Any]) -> bytes:
    headers = b""
    for name, value in ((":message-type", "event"), (":event-type", event_type), (":content-type", "application/json")):
        headers += struct.pack("B", len(name)) + name.encode() + b"\x07" + struct.pack(">H", len(value)) + value.encode()
    body = json.dumps(payload).encode()
    prelude = struct.pack(">II", 16 + len(headers) + len(body), len(headers))
    head = prelude + struct.pack(">I", zlib.crc32(prelude))
    message = head + headers + body
    return message + struct.pack(">I", zlib.crc32(message))


class _Raw:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def stream(self, **_: Any) -> Iterator[bytes]:
        yield self._data

    def read(self, *_: Any, **__: Any) -> bytes:
        return self._data

    def close(self) -> None:
        pass


def bedrock_wire(session: Any, steps: Sequence[Step], *, usage: tuple[int, int] = (10, 5)) -> list[dict[str, Any]]:
    """Answer every ConverseStream request of clients made from `session` with the next scripted step,
    as AWS event-stream frames (no network). Returns the list of request bodies the model received."""
    from botocore.awsrequest import AWSResponse

    queue, requests = list(steps), []

    def handler(request: Any, **_: Any) -> AWSResponse:
        requests.append(json.loads(request.body))
        step = queue.pop(0)
        frames = b""
        for event in _stream_events(step, len(requests), usage):
            ((name, payload),) = event.items()
            if name == "contentBlockStart" and not payload["start"]:
                continue  # Bedrock sends no start event for a text block
            if name.startswith("contentBlock"):
                payload = {**payload, "contentBlockIndex": 0}
            frames += _frame(name, payload)
        return AWSResponse(request.url, 200, {"content-type": "application/vnd.amazon.eventstream"}, _Raw(frames))

    session.events.register("before-send.bedrock-runtime.ConverseStream", handler)
    return requests


# --- servers on free ports -------------------------------------------------------------------------------


@contextmanager
def serve(app: Any) -> Iterator[str]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("test server did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


# --- language-model doubles ------------------------------------------------------------------------------


class RoutedLLM:
    """An LLMProvider that answers by what the system prompt says: first matching marker wins."""

    def __init__(self, replies: Mapping[str, str], *, model: str = "routed", fail: bool = False) -> None:
        self.replies, self.model, self.fail = dict(replies), model, fail
        self.calls: list[tuple[str, str]] = []

    def complete(self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0) -> Completion:
        from genai_platform.application.ports import LLMError

        self.calls.append((system, messages[-1].content))
        if self.fail:
            raise LLMError("voter is down")
        for marker, reply in self.replies.items():
            if marker.lower() in system.lower():
                return Completion(reply, 10, 5, "end_turn")
        raise AssertionError(f"no scripted reply for system prompt {system[:80]!r}")

    def stream(self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0) -> Iterator[str]:
        yield self.complete(messages, system=system, max_tokens=max_tokens, temperature=temperature).text


class FakeRows:
    """The read-only database: it answers every statement with the same rows and remembers the SQL."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    def query(self, sql: str, max_rows: int = 100) -> tuple[list[str], list[list[object]]]:
        self.statements.append(sql)
        return ["identifier", "name"], [["AC-7", "Unsuccessful Logon Attempts"]]


# --- the stack -------------------------------------------------------------------------------------------

DOCS: list[tuple[str, str, str, str]] = [
    ("wiki/AC-7.md", "security-controls", "5", "AC-7 Unsuccessful Logon Attempts: lock the account for at least 15 minutes after 3 failed logon attempts."),
    ("files/policies/password-standard.md", "identity", "2", "Password standard: accounts lock after 5 failed logon attempts, unlocked by the service desk."),
    ("files/policies/payroll-retention.md", "records-management", "1", "Payroll records are retained for 6 years and then destroyed by People Operations."),
]
CLASSIFY_REPLY = '{"label": "non_compliant", "confidence": 0.9, "rationale": "locks after 5 attempts, control AC-7 says 3"}'


def index_docs(embedder: Any, index: Any, collection: str = "corpus") -> None:
    chunks = []
    for uri, domain, version, text in DOCS:
        vector = tuple(embedder.embed([text])[0])
        chunks.append(Chunk(uri, chunk_hash(text, None), 0, text, None, {"domain": domain, "version": version}, vector))
    index.upsert(collection, chunks)



TICKET_JSON = '{"title": "Lockout threshold above AC-7", "description": "Password standard locks at 5 attempts; AC-7 requires 3.", "severity": "high"}'
CHAIN = {
    "[finding-extract]": '{"control_ids": ["AC-7"], "gap": "locks after 5 attempts instead of 3"}',
    "[finding-ticket]": TICKET_JSON,
    "[finding-questions]": '{"questions": ["Which systems enforce the password standard?"]}',
    "[finding-summary]": '{"summary": "The statement matches the control."}',
}


@dataclass
class Stack:
    audit: Any
    gate: Any
    faults: Any
    legacy_url: str
    docs_url: str
    tools_url: str
    rows: FakeRows
    search: Any
    voters: dict[str, RoutedLLM]
    classify: Any
    draft: Any
    prompts: Any
    sql: Any
    tickets_client: Any

    def tickets(self) -> list[dict[str, Any]]:
        import httpx

        return list(httpx.get(f"{self.legacy_url}/tickets", timeout=5).json())

    def runtime(self, models: Mapping[str, Model], **overrides: Any) -> Any:
        from genai_platform.infrastructure.strands_runtime import StrandsAgentRuntime

        arguments: dict[str, Any] = {
            "model_for": lambda role: models[role], "gate": self.gate, "classify": self.classify.execute,
            "draft": self.draft.execute, "docs_url": self.docs_url, "tools_url": self.tools_url,
            "role": "compliance-analyst", "prompts": self.prompts,
        }  # fmt: skip
        return StrandsAgentRuntime(**{**arguments, **overrides})


@contextmanager
def stack(*, voters: Mapping[str, str] | None = None, attempts: int = 3) -> Iterator[Stack]:
    """The whole agent stack on in-memory ports, real guardrails, the real MCP servers and the legacy mock."""
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    from legacy_mock.app import Faults, create_app

    from genai_platform.application.agents import (
        ClassifyCompliance,
        DraftFinding,
        SearchDocuments,
        ToolGate,
    )
    from genai_platform.application.governance import AnswerWithSql
    from genai_platform.domain.agents import AccessPolicy
    from genai_platform.infrastructure.legacy import LegacyTicketClient
    from genai_platform.infrastructure.local.embedders import HashingEmbedder
    from genai_platform.infrastructure.local.memory import InMemoryAuditLog, InMemoryVectorIndex
    from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
    from genai_platform.presentation.mcp import asgi
    from genai_platform.presentation.mcp.docs_search import create_docs_search
    from genai_platform.presentation.mcp.enterprise_tools import create_enterprise_tools

    guard, audit, prompts = engine(), InMemoryAuditLog(), YamlPromptRegistry(ROOT / "prompts")
    embedder, index, faults = HashingEmbedder(), InMemoryVectorIndex(), Faults()
    index_docs(embedder, index)
    access = AccessPolicy({"employee": frozenset({"identity", "security-policy"}), "compliance-analyst": frozenset({"identity", "security-controls", "records-management", "security-policy"})})
    search = SearchDocuments(embedder=embedder, index=index, collection="corpus", guardrails=guard, access=access, audit=audit)
    votes = voters or {"a": CLASSIFY_REPLY, "b": CLASSIFY_REPLY, "c": CLASSIFY_REPLY}
    ensemble = {name: RoutedLLM({"compliance classifier": reply}, model=name) for name, reply in votes.items()}
    chain_llm = RoutedLLM(CHAIN)
    rows = FakeRows()
    sql_llm = RoutedLLM({"postgresql select": '{"sql": "SELECT identifier, name FROM security_controls WHERE identifier = \'AC-7\'"}'})
    sql = AnswerWithSql(llm=sql_llm, prompts=prompts, executor=rows, guardrails=guard, audit=audit, allowed_tables=["retention_schedule", "security_controls"])
    with serve(create_app(faults)) as legacy_url:
        client = LegacyTicketClient(legacy_url, timeout=0.5, attempts=attempts, backoff=0.01)
        docs_app = asgi(create_docs_search(search))
        tools_app = asgi(create_enterprise_tools(sql=sql, tickets=client, approval_secret=SECRET))
        with serve(docs_app) as docs_url, serve(tools_app) as tools_url:
            yield Stack(
                audit=audit, gate=ToolGate(guardrails=guard, audit=audit, secret=SECRET), faults=faults, legacy_url=legacy_url,
                docs_url=docs_url + "/mcp", tools_url=tools_url + "/mcp", rows=rows, search=search, voters=ensemble,
                classify=ClassifyCompliance(voters=ensemble, prompts=prompts, guardrails=guard),
                draft=DraftFinding(llm=chain_llm, prompts=prompts, guardrails=guard), prompts=prompts, sql=sql, tickets_client=client,
            )


class FakeRuntime:
    """An AgentRuntime that pauses once for approval; counts what the service asks of it."""

    def __init__(self, *, fail: bool = False) -> None:
        self.started: list[ReviewTask] = []
        self.resumed: list[tuple[str, tuple[ApprovalDecision, ...]]] = []
        self.cancelled: list[str] = []
        self.closed: list[str] = []
        self.fail, self.gate = fail, threading.Event()

    def start(self, task: ReviewTask) -> RunOutcome:
        self.started.append(task)
        if self.fail:
            raise RuntimeError("model server down")
        ask = ApprovalRequest("ap-" + task.run_id, task.run_id, "supervisor", "create_ticket", {"title": "T"}, "creates a ticket in the legacy system")
        return RunOutcome(RunStatus.AWAITING_APPROVAL, StopReason.INTERRUPT, "", (ask,), (ToolCall("researcher", "search_documents", {}, "ok", "x"),))

    def resume(self, run_id: str, decisions: Sequence[ApprovalDecision]) -> RunOutcome:
        self.resumed.append((run_id, tuple(decisions)))
        self.gate.wait(0.05)
        if decisions[0].approved:
            return RunOutcome(RunStatus.COMPLETED, StopReason.END_TURN, "Ticket T-1 created.", (), ())
        return RunOutcome(RunStatus.DENIED, StopReason.DENIED, "", (), ())

    def cancel(self, run_id: str) -> None:
        self.cancelled.append(run_id)

    def close(self, run_id: str) -> None:
        self.closed.append(run_id)


TICKET = {"title": "Lockout threshold above AC-7", "description": "Password standard locks at 5 attempts; AC-7 requires 3.", "severity": "high"}
STATEMENT = "Accounts lock after 5 failed attempts."
EVIDENCE = "AC-7 requires locking after 3 failed attempts."
FINDING = {"statement": STATEMENT, "label": "non_compliant", "evidence": EVIDENCE}
EXPECTED = [
    ("supervisor", "research"), ("researcher", "search_documents"), ("researcher", "query_compliance_db"),
    ("supervisor", "analyze"), ("analyst", "classify_compliance"), ("supervisor", "write_report"),
    ("writer", "draft_finding"), ("supervisor", "create_ticket"),
]  # fmt: skip


def models(*, approve_flow: bool = True) -> dict[str, ScriptedModel]:
    supervisor: list[Any] = [
        Call("research", {"input": "Find the lockout rule in the password standard and in AC-7"}),
        Call("analyze", {"input": f"Statement: {STATEMENT} Evidence: {EVIDENCE}"}),
        Call("write_report", {"input": "non_compliant: lockout threshold"}),
    ]
    if approve_flow:
        supervisor.append(Call("create_ticket", TICKET))
    return {
        "supervisor": ScriptedModel([*supervisor, Say("Review complete: the ticket was created.")]),
        "researcher": ScriptedModel([
            Call("search_documents", {"query": "failed logon attempts lock the account"}),
            Call("query_compliance_db", {"question": "What is control AC-7?"}),
            Say("The password standard locks at 5 attempts; AC-7 requires 3."),
        ]),
        "analyst": ScriptedModel([Call("classify_compliance", {"statement": STATEMENT, "evidence": EVIDENCE}), Say("non_compliant: the standard allows 5 attempts")]),
        "writer": ScriptedModel([Call("draft_finding", FINDING), Say("Finding drafted: lockout threshold above AC-7")]),
    }  # fmt: skip
