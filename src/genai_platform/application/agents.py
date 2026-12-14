"""The building blocks the agents use: document search with RBAC, the model ensemble that classifies
compliance, a prompt chain with a conditional branch, and the gate every tool call goes through
(guardrails, audit, human approval)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from genai_platform.application.ports import (
    AuditLog,
    Embedder,
    GuardrailEngine,
    KeywordSearchable,
    LLMError,
    LLMProvider,
    PromptRegistry,
    VectorIndex,
)
from genai_platform.application.structured import parse_json_object
from genai_platform.domain.agents import (
    APPROVAL_FIELD,
    AccessPolicy,
    Label,
    ToolCall,
    Verdict,
    Vote,
    approval_token,
    tally,
)
from genai_platform.domain.answers import Message, reciprocal_rank_fusion
from genai_platform.domain.documents import SearchHit
from genai_platform.domain.governance import AuditEvent

SEARCH_SUBJECT = "search"
# Reasoning models spend a few hundred tokens thinking before the JSON; a tight cap truncates them.
VOTE_TOKENS = 1024
CHAIN_TOKENS = 1024
CLASSIFY_PROMPT = "compliance-classify"
CLASSIFY_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "required": ["label", "confidence", "rationale"],
    "properties": {
        "label": {"enum": [label.value for label in Label]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "rationale": {"type": "string"},
    },
    "additionalProperties": False,
}


# --- document search ---


@dataclass(frozen=True)
class DocHit:
    doc_id: str
    text: str
    score: float
    domain: str
    version: str


@dataclass(frozen=True)
class SearchOutcome:
    hits: tuple[DocHit, ...] = ()
    blocked: bool = False
    reason: str = ""


class SearchDocuments:
    """Hybrid search over the corpus for an agent: the query passes the input guardrail, only
    passages the caller's role may read come back, a passage addressed to the model is dropped."""

    def __init__(  # noqa: PLR0913 - ports plus the access policy, keyword-only
        self,
        *,
        embedder: Embedder,
        index: VectorIndex,
        collection: str,
        guardrails: GuardrailEngine,
        access: AccessPolicy,
        audit: AuditLog | None = None,
        candidates: int = 20,
    ) -> None:
        self._embedder, self._index, self._collection = embedder, index, collection
        self._guard, self._access, self._audit, self._candidates = (
            guardrails,
            access,
            audit,
            candidates,
        )

    def execute(self, query: str, *, role: str, top_k: int = 5) -> SearchOutcome:
        checked = self._guard.check_input(query)
        if not checked.allowed:
            self._record("search_blocked", checked.reason, {"role": role, "query": checked.text})
            return SearchOutcome(blocked=True, reason=checked.reason)
        n = max(self._candidates, top_k * 4)
        vector = self._embedder.embed([checked.text])[0]
        rankings = [self._index.search(self._collection, vector, n)]
        if isinstance(self._index, KeywordSearchable):
            rankings.append(self._index.keyword_search(self._collection, checked.text, n))
        found: dict[tuple[str, str], SearchHit] = {}
        for hits in rankings:
            for hit in hits:
                found.setdefault((hit.doc_id, hit.text), hit)
        fused = reciprocal_rank_fusion([[(h.doc_id, h.text) for h in hits] for hits in rankings])
        out: list[DocHit] = []
        for key, score in fused:
            hit = found[key]
            domain = hit.metadata.get("domain", "")
            if not self._access.allows_any(role.split(","), domain):  # "a,b": the caller's roles
                continue  # a passage the role may not read does not even show up as absent
            if not self._guard.check_document(hit.text).allowed:
                self._record("search_quarantined", "indirect injection", {"doc_id": hit.doc_id})
                continue
            out.append(
                DocHit(
                    hit.doc_id, hit.text, round(score, 4), domain, hit.metadata.get("version", "")
                )
            )
            if len(out) == top_k:
                break
        return SearchOutcome(tuple(out))

    def _record(self, kind: str, reason: str, detail: Mapping[str, Any]) -> None:
        if self._audit:
            self._audit.record(AuditEvent(kind, SEARCH_SUBJECT, reason, detail))


# --- the ensemble ---


class ClassifyCompliance:
    """Ask each specialised model for a label and let the vote decide (see domain.tally). A model
    that fails or answers outside the schema abstains; the review goes on with the others."""

    def __init__(
        self,
        *,
        voters: Mapping[str, LLMProvider],
        prompts: PromptRegistry,
        guardrails: GuardrailEngine,
    ) -> None:
        self._voters, self._prompts, self._guard = dict(voters), prompts, guardrails

    def execute(self, statement: str, evidence: str) -> Verdict:
        template = self._prompts.get(CLASSIFY_PROMPT)
        prompt = template.render(statement=statement, evidence=evidence)
        return tally(
            [self._vote(name, llm, template.system, prompt) for name, llm in self._voters.items()]
        )

    def _vote(self, name: str, llm: LLMProvider, system: str, prompt: str) -> Vote:
        try:
            raw = llm.complete(
                [Message("user", prompt)], system=system, max_tokens=VOTE_TOKENS
            ).text
        except LLMError as error:
            return Vote(name, None, rationale=f"model failed: {error}")
        payload = parse_json_object(raw)
        if errors := self._guard.validate(payload, CLASSIFY_SCHEMA):
            return Vote(name, None, rationale=f"outside the schema: {errors[0]}")
        assert isinstance(payload, dict)  # noqa: S101 - guaranteed by the schema
        return Vote(
            name, Label(payload["label"]), float(payload["confidence"]), str(payload["rationale"])
        )


# --- the prompt chain ---


class ChainError(ValueError):
    pass


@dataclass(frozen=True)
class ChainStep:
    name: str
    prompt: str  # name in the prompt registry
    schema: Mapping[str, Any]  # JSON Schema of the step's output
    route: Callable[[Mapping[str, Any]], str | None] = lambda _output: None  # next step, None ends


@dataclass(frozen=True)
class ChainResult:
    trail: tuple[str, ...]
    outputs: Mapping[str, Mapping[str, Any]]


class PromptChain:
    """Governed prompts run in sequence; each output is validated, becomes variables of the next
    prompts, and decides which step comes next (a conditional branch). A step limit stops loops."""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        prompts: PromptRegistry,
        guardrails: GuardrailEngine,
        steps: Sequence[ChainStep],
        max_steps: int = 6,
    ) -> None:
        self._llm, self._prompts, self._guard = llm, prompts, guardrails
        self._steps, self._max = {s.name: s for s in steps}, max_steps

    def run(self, start: str, variables: Mapping[str, str]) -> ChainResult:
        values, trail = dict(variables), list[str]()
        outputs: dict[str, Mapping[str, Any]] = {}
        current: str | None = start
        while current is not None:
            if len(trail) >= self._max:
                raise ChainError(f"step limit ({self._max}) reached after {' > '.join(trail)}")
            step = self._steps[current]
            template = self._prompts.get(step.prompt)
            raw = self._llm.complete(
                [Message("user", template.render(**values))],
                system=template.system,
                max_tokens=CHAIN_TOKENS,
            ).text
            payload = parse_json_object(raw)
            if errors := self._guard.validate(payload, step.schema):
                raise ChainError(
                    f"step {step.name} ({step.prompt}): output breaks its schema: {errors[0]}"
                )
            assert isinstance(payload, dict)  # noqa: S101 - guaranteed by the schema
            trail.append(step.name)
            outputs[step.name] = payload
            values.update(
                {k: v if isinstance(v, str) else json.dumps(v) for k, v in payload.items()}
            )
            current = step.route(payload)
        return ChainResult(tuple(trail), outputs)


@dataclass(frozen=True)
class Finding:
    kind: str  # ticket | questions | summary
    title: str
    body: str
    severity: str


_EXTRACT = {
    "type": "object",
    "required": ["control_ids", "gap"],
    "properties": {
        "control_ids": {"type": "array", "items": {"type": "string"}},
        "gap": {"type": "string"},
    },
}
_TICKET = {
    "type": "object",
    "required": ["title", "description", "severity"],
    "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 200},
        "description": {"type": "string", "minLength": 1},
        "severity": {"enum": ["low", "medium", "high"]},
    },
}
_QUESTIONS = {
    "type": "object",
    "required": ["questions"],
    "properties": {"questions": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
}
_SUMMARY = {
    "type": "object",
    "required": ["summary"],
    "properties": {"summary": {"type": "string"}},
}
_BRANCH = {
    Label.NON_COMPLIANT: "ticket",
    Label.NEEDS_REVIEW: "questions",
    Label.COMPLIANT: "summary",
}


class DraftFinding:
    """extract -> (verdict decides) ticket | questions | summary."""

    def __init__(
        self, *, llm: LLMProvider, prompts: PromptRegistry, guardrails: GuardrailEngine
    ) -> None:
        self._llm, self._prompts, self._guard = llm, prompts, guardrails

    def execute(self, statement: str, label: Label, evidence: str) -> Finding:
        branch = _BRANCH[label]
        steps = [
            ChainStep("extract", "finding-extract", _EXTRACT, lambda _out: branch),
            ChainStep("ticket", "finding-ticket", _TICKET),
            ChainStep("questions", "finding-questions", _QUESTIONS),
            ChainStep("summary", "finding-summary", _SUMMARY),
        ]
        chain = PromptChain(
            llm=self._llm, prompts=self._prompts, guardrails=self._guard, steps=steps
        )
        result = chain.run("extract", {"statement": statement, "evidence": evidence})
        out = result.outputs[result.trail[-1]]
        match result.trail[-1]:
            case "ticket":
                return Finding("ticket", out["title"], out["description"], out["severity"])
            case "questions":
                return Finding(
                    "questions", "Questions for the reviewer", "\n".join(out["questions"]), "medium"
                )
            case _:
                return Finding("summary", "No finding", out["summary"], "low")


# --- the tool gate ---

# Delegation between the agents of a run (agents-as-tools, swarm handoffs): what crosses it was
# screened where it entered (tool results, the request), so these are audited and trailed only.
INTERNAL_TOOLS = frozenset({"research", "analyze", "write_report", "handoff_to_agent"})
_TRAIL_OUTPUT = 2000
_SHORT = 12  # shorter values skip the injection classifier (only noise there), never the PII mask


@dataclass(frozen=True)
class GateDecision:
    action: str  # allow | approve | block
    arguments: Mapping[str, Any]  # what may be sent: PII masked, no approval token
    reason: str = ""


class ToolGate:
    """Every tool call of every agent goes through here: arguments through the input guardrail,
    results through the document guardrail, a trail and an audit event for each, and a human
    approval (with a token the tool verifies) for the tools that change something outside."""

    def __init__(
        self,
        *,
        guardrails: GuardrailEngine,
        audit: AuditLog,
        secret: bytes,
        approval_required: Collection[str] = frozenset({"create_ticket"}),
        internal_tools: Collection[str] = INTERNAL_TOOLS,
    ) -> None:
        self._guard, self._audit, self._secret = guardrails, audit, secret
        self._approval, self._internal = frozenset(approval_required), frozenset(internal_tools)
        self._trails: dict[str, list[ToolCall]] = {}
        self._lock = threading.Lock()

    def screen_request(self, run_id: str, question: str) -> GateDecision:
        """The review's own question goes through the input guardrail before any agent sees it."""
        checked = self._guard.check_input(question)
        if not checked.allowed:
            detail = {"question": checked.text}
            self._audit.record(AuditEvent("request_blocked", run_id, checked.reason, detail))
            return GateDecision("block", {"question": checked.text}, checked.reason)
        return GateDecision("allow", {"question": checked.text})

    def before(
        self, run_id: str, agent: str, tool: str, arguments: Mapping[str, Any]
    ) -> GateDecision:
        if tool in self._internal:  # delegation between agents: audited, not screened again
            internal = {k: v for k, v in arguments.items() if k != APPROVAL_FIELD}
            self._add(run_id, ToolCall(agent, tool, internal, "running"))
            return GateDecision("allow", internal)
        clean: dict[str, Any] = {}
        for key, value in arguments.items():
            if key == APPROVAL_FIELD:
                continue  # a model cannot present its own approval
            if isinstance(value, str) and len(value.strip()) >= _SHORT:
                checked = self._guard.check_input(value)
                if not checked.allowed:
                    return self._blocked(run_id, agent, tool, clean, "tool_blocked", checked.reason)
                clean[key] = checked.text
            elif isinstance(value, str):
                clean[key] = self._guard.redact(value)  # too short to carry an instruction, not PII
            else:
                clean[key] = value
        if tool in self._approval:
            self._log(run_id, "tool_approval_requested", agent, tool, clean)
            return GateDecision("approve", clean)
        self._add(run_id, ToolCall(agent, tool, clean, "running"))  # keeps the order of the calls
        return GateDecision("allow", clean)

    def grant(  # noqa: PLR0913, PLR0917
        self,
        run_id: str,
        agent: str,
        tool: str,
        arguments: Mapping[str, Any],
        approval_id: str,
        decided_by: str = "",
    ) -> dict[str, Any]:
        """The human approved: the arguments plus the token the tool will verify."""
        clean = {k: v for k, v in arguments.items() if k != APPROVAL_FIELD}
        self._log(
            run_id,
            "tool_approved",
            agent,
            tool,
            clean,
            approval_id=approval_id,
            decided_by=decided_by,
        )
        self._add(run_id, ToolCall(agent, tool, clean, "running"))
        return {**clean, APPROVAL_FIELD: approval_token(self._secret, approval_id, tool, clean)}

    def deny(  # noqa: PLR0913, PLR0917
        self,
        run_id: str,
        agent: str,
        tool: str,
        arguments: Mapping[str, Any],
        approval_id: str,
        decided_by: str = "",
    ) -> None:
        clean = {k: v for k, v in arguments.items() if k != APPROVAL_FIELD}
        self._add(run_id, ToolCall(agent, tool, clean, "denied"))
        self._log(
            run_id,
            "tool_denied",
            agent,
            tool,
            clean,
            approval_id=approval_id,
            decided_by=decided_by,
        )

    def after(  # noqa: PLR0913
        self,
        run_id: str,
        agent: str,
        tool: str,
        arguments: Mapping[str, Any],
        output: str,
        *,
        ok: bool,
    ) -> str:
        """What the model gets back: the output, or a notice if it carries instructions for it."""
        clean = {k: v for k, v in arguments.items() if k != APPROVAL_FIELD}
        if ok and tool not in self._internal:
            checked = self._guard.check_document(output)
            if not checked.allowed:
                notice = f"[blocked by the content policy: {checked.reason}]"
                self._settle(run_id, ToolCall(agent, tool, clean, "blocked", notice))
                self._log(run_id, "tool_output_blocked", agent, tool, clean, reason=checked.reason)
                return notice
        status = "ok" if ok else "error"
        self._settle(run_id, ToolCall(agent, tool, clean, status, output[:_TRAIL_OUTPUT]))
        self._log(run_id, "tool_call", agent, tool, clean, status=status, output=output[:500])
        return output

    def trail(self, run_id: str) -> tuple[ToolCall, ...]:
        with self._lock:
            return tuple(self._trails.get(run_id, ()))

    def _blocked(  # noqa: PLR0913, PLR0917
        self,
        run_id: str,
        agent: str,
        tool: str,
        arguments: Mapping[str, Any],
        kind: str,
        reason: str,
    ) -> GateDecision:
        self._add(run_id, ToolCall(agent, tool, arguments, "blocked", reason))
        self._log(run_id, kind, agent, tool, arguments, reason=reason)
        return GateDecision("block", arguments, reason)

    def settle(self, run_id: str) -> None:
        """A run is over: calls that never reported back are marked as interrupted."""
        with self._lock:
            trail = self._trails.get(run_id, [])
            for i, call in enumerate(trail):
                if call.status == "running":
                    trail[i] = replace(
                        call, status="error", output="interrupted before it finished"
                    )

    def forget(self, run_id: str) -> None:
        """A run is closed and its outcome (with the trail) was handed over: drop its records."""
        with self._lock:
            self._trails.pop(run_id, None)

    def _add(self, run_id: str, call: ToolCall) -> None:
        with self._lock:
            self._trails.setdefault(run_id, []).append(call)

    def _settle(self, run_id: str, done: ToolCall) -> None:
        """Replace the placeholder left when the call started (the trail keeps the call order)."""
        with self._lock:
            trail = self._trails.setdefault(run_id, [])
            for i in range(len(trail) - 1, -1, -1):
                c = trail[i]
                same = (c.agent, c.tool, dict(c.arguments)) == (
                    done.agent,
                    done.tool,
                    dict(done.arguments),
                )
                if c.status == "running" and same:
                    trail[i] = done
                    return
            trail.append(done)

    def _log(  # noqa: PLR0913
        self,
        run_id: str,
        kind: str,
        agent: str,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        reason: str = "",
        **detail: Any,
    ) -> None:
        self._audit.record(
            AuditEvent(
                kind,
                run_id,
                reason,
                {"agent": agent, "tool": tool, "arguments": dict(arguments), **detail},
            )
        )
