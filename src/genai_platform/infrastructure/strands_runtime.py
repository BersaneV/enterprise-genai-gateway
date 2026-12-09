"""AgentRuntime on Strands Agents: a supervisor with a researcher, a compliance analyst and a writer
as agents-as-tools, or the same specialists as a Graph (a pipeline with a conditional edge) or a
Swarm (handoffs). The model comes from `model_for(role)`: Ollama locally, Bedrock on AWS.

Every tool call of every agent goes through the ToolGate (guardrails, audit, trail). A tool that
needs a human (create_ticket) raises a Strands interrupt: the run pauses, keeps its agents and MCP
connections, and `resume` continues it with the decision. Limits become stop reasons: turns and
tokens come from the SDK, time from a timer that cancels the run, nodes and handoffs from the
Graph and Swarm.

shortcut: a paused run lives in this process (its agents and MCP clients); a restart drops it. The
session memory (`sessions`) is persisted, the interrupt state is not.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from strands import Agent, tool
from strands.hooks import AfterToolCallEvent, BeforeToolCallEvent, HookProvider, HookRegistry
from strands.models.model import Model
from strands.multiagent import GraphBuilder, Swarm
from strands.multiagent.base import Status
from strands.session.session_manager import SessionManager
from strands.tools.mcp import MCPClient
from strands.types.tools import ToolContext

from genai_platform.application.agents import Finding, ToolGate
from genai_platform.application.ports import PromptRegistry
from genai_platform.domain.agents import (
    MODES,
    ApprovalDecision,
    ApprovalRequest,
    Label,
    Limits,
    ReviewTask,
    RunOutcome,
    RunStatus,
    StopReason,
    Verdict,
)

ROLE_HEADER = "x-gateway-role"
_LABEL = re.compile(r"non_compliant|needs_review|compliant")
_SDK_STOP = {
    "limit_turns": StopReason.LIMIT_TURNS,
    "limit_total_tokens": StopReason.LIMIT_TOKENS,
    "limit_output_tokens": StopReason.LIMIT_TOKENS,
}


def label_of(text: str) -> Label:
    """The first verdict word in an analyst's reply; none means a human has to look."""
    found = _LABEL.search(text.lower())
    return Label(found.group(0)) if found else Label.NEEDS_REVIEW


def _text(result: Any) -> str:
    return str(result).strip()


def _stop(clients: list[MCPClient]) -> None:
    for client in clients:
        with contextlib.suppress(Exception):  # releasing resources must not raise
            client.stop(None, None, None)


@dataclass
class _Run:
    task: ReviewTask
    agents: dict[str, Agent]
    top: Any  # the supervisor Agent, a Graph or a Swarm
    clients: list[MCPClient]
    lock: threading.Lock = field(default_factory=threading.Lock)
    signal: threading.Event = field(default_factory=threading.Event)
    executing: bool = False
    cancelled: bool = False
    timed_out: bool = False
    denied: bool = False
    pending: dict[str, ApprovalRequest] = field(default_factory=dict)  # approval id -> request
    interrupt_ids: dict[str, str] = field(
        default_factory=dict
    )  # approval id -> Strands interrupt id
    screened: dict[str, dict[str, Any]] = field(
        default_factory=dict
    )  # tool use id -> screened args
    decisions: dict[str, ApprovalDecision] = field(default_factory=dict)


class _Hooks(HookProvider):
    """Wires one run's ToolGate and human approvals into the tool lifecycle of an agent."""

    def __init__(self, gate: ToolGate, run: Callable[[], _Run]) -> None:
        self._gate, self._run = gate, run

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.before)
        registry.add_callback(AfterToolCallEvent, self.after)

    def before(self, event: BeforeToolCallEvent) -> None:
        run, agent = self._run(), event.agent.name
        run_id, use = run.task.run_id, event.tool_use
        name, use_id = use["name"], f"{agent}:{use['toolUseId']}"  # ids repeat across models
        if use_id not in run.screened:  # a resumed call is not screened (and audited) twice
            decision = self._gate.before(run_id, agent, name, dict(use.get("input") or {}))
            if decision.action == "block":
                event.cancel_tool = f"blocked by the content policy: {decision.reason}"
                return
            run.screened[use_id] = {
                "action": decision.action,
                "arguments": dict(decision.arguments),
            }
        screened = run.screened[use_id]
        use["input"] = screened["arguments"]
        if screened["action"] != "approve":
            return
        approval_id = hashlib.sha256(f"{run_id}:{use_id}".encode()).hexdigest()[:16]
        reason = {
            "approval_id": approval_id,
            "agent": agent,
            "tool": name,
            "arguments": screened["arguments"],
        }
        answer = event.interrupt("approval", reason=reason)  # pauses here until a human answers
        if answer.get("approved"):
            use["input"] = self._gate.grant(
                run_id,
                agent,
                name,
                screened["arguments"],
                approval_id,
                answer.get("decided_by", ""),
            )
        else:
            self._gate.deny(
                run_id,
                agent,
                name,
                screened["arguments"],
                approval_id,
                answer.get("decided_by", ""),
            )
            event.cancel_tool = "denied by a human reviewer"
            run.denied = True
            run.signal.set()  # a denial ends the run: the agent must not look for another way

    def after(self, event: AfterToolCallEvent) -> None:
        if event.cancel_message is not None:
            return  # blocked or denied: the gate recorded it already
        run = self._run()
        content = event.result.get("content") or []
        text = "\n".join(str(c["text"]) for c in content if isinstance(c, dict) and "text" in c)
        safe = self._gate.after(
            run.task.run_id,
            event.agent.name,
            event.tool_use["name"],
            dict(event.tool_use.get("input") or {}),
            text,
            ok=event.result.get("status") == "success",
        )
        if safe != text:
            event.result = {**event.result, "status": "error", "content": [{"text": safe}]}


class StrandsAgentRuntime:
    def __init__(  # noqa: PLR0913
        self,
        *,
        model_for: Callable[[str], Model],
        gate: ToolGate,
        classify: Callable[[str, str], Verdict],
        draft: Callable[[str, Label, str], Finding],
        docs_url: str,
        tools_url: str,
        role: str,
        prompts: PromptRegistry,
        sessions: Callable[[str], SessionManager] | None = None,
    ) -> None:
        self._model_for, self._gate, self._classify, self._draft = model_for, gate, classify, draft
        self._docs_url, self._tools_url, self._role = docs_url, tools_url, role
        self._prompts, self._sessions = prompts, sessions
        self._runs: dict[str, _Run] = {}
        self._precancelled: set[str] = set()
        self._lock = threading.Lock()

    # --- the AgentRuntime port ---

    def start(self, task: ReviewTask) -> RunOutcome:
        if task.mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, got {task.mode!r}")
        if self._cancelled_early(task.run_id):
            return self._early_cancel()
        screened = self._gate.screen_request(task.run_id, task.question)
        if screened.action == "block":
            error = f"blocked by the content policy: {screened.reason}"
            return RunOutcome(RunStatus.STOPPED, StopReason.BLOCKED, error=error)
        run = self._build(task)
        run.executing = True  # a cancel before the first model call must not close it from under us
        with self._lock:
            early = task.run_id in self._precancelled  # cancelled while the agents were being built
            self._precancelled.discard(task.run_id)
            if not early:
                self._runs[task.run_id] = run
        if early:
            _stop(run.clients)
            return self._early_cancel()
        return self._invoke(run, str(screened.arguments["question"]))

    def _cancelled_early(self, run_id: str) -> bool:
        with self._lock:
            if run_id in self._precancelled:
                self._precancelled.discard(run_id)
                return True
        return False

    @staticmethod
    def _early_cancel() -> RunOutcome:
        return RunOutcome(
            RunStatus.CANCELLED, StopReason.CANCELLED, error="cancelled before it started"
        )

    def resume(self, run_id: str, decisions: list[ApprovalDecision] | Any) -> RunOutcome:
        run = self._run(run_id)
        responses = []
        with run.lock:
            for decision in decisions:
                if decision.approval_id not in run.pending:
                    raise ValueError(
                        f"no pending approval {decision.approval_id!r} in run {run_id}"
                    )
                answer = {"approved": decision.approved, "decided_by": decision.decided_by}
                responses.append(
                    {
                        "interruptResponse": {
                            "interruptId": run.interrupt_ids[decision.approval_id],
                            "response": answer,
                        }
                    }
                )
            run.pending.clear()
            run.interrupt_ids.clear()
            run.executing = True
        return self._invoke(run, responses)

    def cancel(self, run_id: str) -> None:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                self._precancelled.add(run_id)  # not started yet: start() will refuse it
                return
        run.cancelled = True
        run.signal.set()
        for agent in list(run.agents.values()):
            agent.cancel()
        if not run.executing:  # paused: nothing will report back, release it now
            self.close(run_id)

    def close(self, run_id: str) -> None:
        with self._lock:
            self._precancelled.discard(run_id)  # a start() that will not come needs no marker
            run = self._runs.pop(run_id, None)
        if run is None:
            return
        _stop(run.clients)
        self._gate.forget(run_id)

    def active_runs(self) -> set[str]:
        with self._lock:
            return set(self._runs)

    def precancelled_runs(self) -> set[str]:
        with self._lock:
            return set(self._precancelled)

    # --- building ---

    def _run(self, run_id: str) -> _Run:
        with self._lock:
            if run_id not in self._runs:
                raise KeyError(run_id)
            return self._runs[run_id]

    def _build(self, task: ReviewTask) -> _Run:
        # The agents act with the roles of whoever asked, so they can never read more than the
        # caller; the service-level role is only for callers that carry none (no authentication).
        role = ",".join(task.roles) or self._role
        clients = [
            MCPClient(url=self._docs_url, headers={ROLE_HEADER: role}),
            MCPClient(url=self._tools_url, headers={ROLE_HEADER: role}),
        ]
        try:
            for client in clients:
                client.start()
            mcp = {t.tool_name: t for client in clients for t in client.list_tools_sync()}
            run = _Run(task, {}, None, clients)
            hooks = _Hooks(self._gate, lambda: run)
            run.top = self._top(task, run, mcp, hooks)
        except BaseException:
            _stop(clients)
            raise
        return run

    def _agent(self, role: str, tools: list[Any], hooks: _Hooks, **extra: Any) -> Agent:
        system = self._prompts.get(f"agent-{role}").system
        return Agent(
            name=role,
            model=self._model_for(role),
            tools=tools,
            system_prompt=system,
            hooks=[hooks],
            callback_handler=None,
            **extra,
        )

    def _specialist(self, role: str, mcp: Mapping[str, Any], hooks: _Hooks) -> Agent:
        classify, draft = self._classify, self._draft

        @tool
        def classify_compliance(statement: str, evidence: str) -> str:
            """Classify whether a statement complies with the evidence by a vote of models.
            Returns the label (compliant, needs_review, non_compliant), agreement and each vote."""
            verdict = classify(statement, evidence)
            return json.dumps(
                {
                    "label": verdict.label.value,
                    "agreement": round(verdict.agreement, 2),
                    "votes": {
                        v.voter: v.label.value if v.label else "abstained" for v in verdict.votes
                    },
                }
            )

        @tool
        def draft_finding(statement: str, label: str, evidence: str) -> str:
            """Draft the finding of a review: a ticket (non_compliant), reviewer questions
            (needs_review) or a closing summary (compliant)."""
            finding = draft(statement, Label(label), evidence)
            return json.dumps(
                {
                    "kind": finding.kind,
                    "title": finding.title,
                    "body": finding.body,
                    "severity": finding.severity,
                }
            )

        tools = {
            "researcher": [mcp["search_documents"], mcp["query_compliance_db"]],
            "analyst": [classify_compliance],
            "writer": [draft_finding],
        }[role]
        return self._agent(role, tools, hooks)

    def _top(self, task: ReviewTask, run: _Run, mcp: Mapping[str, Any], hooks: _Hooks) -> Any:
        limits = task.limits
        if task.mode in {"graph", "swarm"}:
            agents = {
                r: self._specialist(r, mcp, hooks) for r in ("researcher", "analyst", "writer")
            }
            run.agents.update(agents)
        if task.mode == "graph":
            builder = GraphBuilder()
            for name, agent in agents.items():
                builder.add_node(agent, name)
            builder.add_edge("researcher", "analyst")
            builder.add_edge(
                "analyst",
                "writer",
                condition=lambda state: (
                    label_of(_text(state.results["analyst"].result)) is not Label.COMPLIANT
                ),
            )
            builder.set_max_node_executions(limits.nodes)
            builder.set_execution_timeout(limits.timeout_seconds)
            return builder.build()
        if task.mode == "swarm":
            return Swarm(
                list(agents.values()),
                entry_point=agents["researcher"],
                max_handoffs=limits.handoffs,
                max_iterations=limits.nodes,
                execution_timeout=limits.timeout_seconds,
                node_timeout=limits.timeout_seconds,
            )

        def delegate(role: str, name: str, description: str) -> Any:
            # agents-as-tools: the specialist is built when the supervisor first needs it, joins the
            # request (limits and token usage are shared) and sees the run's cancellation.
            @tool(name=name, description=description, context=True)
            def call(input: str, tool_context: ToolContext) -> str:
                agent = self._specialist(role, mcp, hooks)
                run.agents[f"{role}#{len(run.agents)}"] = agent
                result = agent(
                    input,
                    invocation_context=tool_context.invocation_context,
                    cancel_signal=run.signal,
                )
                if result.stop_reason not in {"end_turn", "cancelled"}:
                    return f"[the {role} stopped early ({result.stop_reason}); incomplete answer]"
                return _text(result)

            return call

        tools = [
            delegate(
                "researcher", "research", "Find evidence in documents and the compliance database."
            ),
            delegate(
                "analyst", "analyze", "Decide if a statement complies with the evidence you pass."
            ),
            delegate(
                "writer",
                "write_report",
                "Draft the finding (ticket, questions, summary) of a verdict.",
            ),
            mcp["create_ticket"],
        ]
        extra: dict[str, Any] = {"agent_id": "supervisor"}
        if self._sessions is not None:
            extra["session_manager"] = self._sessions(task.session_id)
        supervisor = self._agent("supervisor", tools, hooks, **extra)
        run.agents["supervisor"] = supervisor
        return supervisor

    # --- running ---

    def _invoke(self, run: _Run, prompt: Any) -> RunOutcome:
        task = run.task
        with run.lock:
            run.signal, run.executing = threading.Event(), True
            timer = threading.Timer(task.limits.timeout_seconds, self._time_out, args=(run,))
            timer.daemon = True
            if task.mode == "supervisor":
                timer.start()
            try:
                outcome = self._execute(run, prompt)
            except BaseException:
                self.close(task.run_id)
                raise
            finally:
                timer.cancel()
                run.executing = False
            if outcome.status is not RunStatus.AWAITING_APPROVAL:
                self.close(task.run_id)
            return outcome

    def _time_out(self, run: _Run) -> None:
        run.timed_out = True
        run.signal.set()
        for agent in list(run.agents.values()):
            agent.cancel()

    def _execute(self, run: _Run, prompt: Any) -> RunOutcome:
        task, limits = run.task, run.task.limits
        if task.mode == "supervisor":
            sdk = {"turns": limits.turns, "total_tokens": limits.total_tokens}
            result = run.top(prompt, limits=sdk, cancel_signal=run.signal)
            return self._agent_outcome(run, result)
        return self._multi_outcome(run, run.top(prompt))

    def _outcome(
        self,
        run: _Run,
        status: RunStatus,
        reason: StopReason,
        usage: Mapping[str, Any],
        **fields: Any,
    ) -> RunOutcome:
        run_id = run.task.run_id
        if status is not RunStatus.AWAITING_APPROVAL:
            self._gate.settle(run_id)  # calls that never reported back are not "running"
        if status not in {RunStatus.COMPLETED, RunStatus.AWAITING_APPROVAL}:
            fields.setdefault("error", f"stopped: {reason.value}")
        return RunOutcome(
            status,
            reason,
            trail=self._gate.trail(run_id),
            input_tokens=int(usage.get("inputTokens", 0)),
            output_tokens=int(usage.get("outputTokens", 0)),
            **fields,
        )

    def _agent_outcome(self, run: _Run, result: Any) -> RunOutcome:
        context = getattr(result, "invocation_context", None)
        usage = context.usage if context is not None else result.metrics.accumulated_usage
        stop = str(result.stop_reason)
        if stop == "interrupt" and result.interrupts and not run.denied:
            requests = tuple(self._request(run, i) for i in result.interrupts)
            return self._outcome(
                run, RunStatus.AWAITING_APPROVAL, StopReason.INTERRUPT, usage, approvals=requests
            )
        status, reason, fields = self._agent_stop(run, result, stop)
        return self._outcome(run, status, reason, usage, **fields)

    def _agent_stop(
        self, run: _Run, result: Any, stop: str
    ) -> tuple[RunStatus, StopReason, dict[str, Any]]:
        """Why a supervisor run ended; our own causes (denial, cancel, timer) win over the SDK's."""
        if run.denied:
            return RunStatus.DENIED, StopReason.DENIED, {}
        finished = stop == "end_turn"  # a cancel or the timer that came too late changes nothing
        if (run.cancelled and not finished) or (stop == "cancelled" and not run.timed_out):
            return RunStatus.CANCELLED, StopReason.CANCELLED, {}
        if run.timed_out and not finished:
            return RunStatus.STOPPED, StopReason.LIMIT_TIME, {}
        if stop in _SDK_STOP:
            return RunStatus.STOPPED, _SDK_STOP[stop], {}
        if stop == "end_turn":
            return RunStatus.COMPLETED, StopReason.END_TURN, {"answer": _text(result)}
        return RunStatus.FAILED, StopReason.ERROR, {"error": f"the model stopped: {stop}"}

    def _request(self, run: _Run, interrupt: Any) -> ApprovalRequest:
        reason = interrupt.reason
        request = ApprovalRequest(
            reason["approval_id"],
            run.task.run_id,
            reason["agent"],
            reason["tool"],
            reason["arguments"],
            f"{reason['agent']} wants to run {reason['tool']}",
        )
        run.pending[request.id] = request
        run.interrupt_ids[request.id] = interrupt.id
        return request

    def _multi_outcome(self, run: _Run, result: Any) -> RunOutcome:
        usage = result.accumulated_usage
        if run.cancelled:
            return self._outcome(run, RunStatus.CANCELLED, StopReason.CANCELLED, usage)
        if result.status is Status.COMPLETED:
            answer = _text(result.results[self._last_node(run)].result)
            return self._outcome(
                run, RunStatus.COMPLETED, StopReason.END_TURN, usage, answer=answer
            )
        if (limit := self._limit_reached(run, result)) is not None:
            return self._outcome(run, RunStatus.STOPPED, limit, usage)
        error = f"the {run.task.mode} failed: {result.status.value}"
        return self._outcome(run, RunStatus.FAILED, StopReason.ERROR, usage, error=error)

    def _last_node(self, run: _Run) -> str:
        state = run.top.state
        history = state.execution_order if run.task.mode == "graph" else state.node_history
        return str(history[-1].node_id)

    def _limit_reached(self, run: _Run, result: Any) -> StopReason | None:
        """The SDK only says FAILED; the order of its checks tells which limit it was."""
        limits: Limits = run.task.limits
        state = run.top.state
        if run.task.mode == "swarm":
            executed = len(state.node_history)
            if executed == limits.handoffs:  # the SDK stops exactly at its limit
                return StopReason.LIMIT_HANDOFFS
        else:
            executed = len(state.execution_order)
        if executed >= limits.nodes:
            return StopReason.LIMIT_NODES
        if result.execution_time >= limits.timeout_seconds * 1000:
            return StopReason.LIMIT_TIME
        return None
