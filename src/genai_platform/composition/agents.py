"""Composition of the agents: review service, MCP servers and demo. ENV=local or ENV=aws.

Run (each in its own terminal, with `make up` and the corpus ingested):
  uv run python -m genai_platform.composition.agents legacy-mock          # port 8200
  uv run python -m genai_platform.composition.agents docs-search          # port 8101
  uv run python -m genai_platform.composition.agents enterprise-tools     # port 8102
or everything in one process with the real model:  make demo-agents
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import boto3
from strands.models.model import Model
from strands.session.session_manager import SessionManager

from genai_platform.application.agents import (
    ClassifyCompliance,
    DraftFinding,
    SearchDocuments,
    ToolGate,
)
from genai_platform.application.governance import AnswerWithSql
from genai_platform.application.ports import (
    AuditLog,
    EventPublisher,
    GuardrailEngine,
    LLMProvider,
    PromptRegistry,
    TicketSystem,
)
from genai_platform.application.reviews import ReviewService
from genai_platform.composition.governance import guardrails_and_audit, text_to_sql
from genai_platform.composition.ingestion import Adapters, build
from genai_platform.infrastructure.aws.agents import bedrock_models, s3_sessions
from genai_platform.infrastructure.aws.bedrock import BedrockConverse
from genai_platform.infrastructure.aws.events import EventBridgePublisher
from genai_platform.infrastructure.legacy import LegacyTicketClient
from genai_platform.infrastructure.local.access import load_access
from genai_platform.infrastructure.local.agents import file_sessions, ollama_models
from genai_platform.infrastructure.local.events import InMemoryEventPublisher
from genai_platform.infrastructure.local.ollama_chat import OllamaChat
from genai_platform.infrastructure.strands_runtime import StrandsAgentRuntime

ROOT = Path(__file__).resolve().parents[3]
ACCESS = Path(os.environ.get("ACCESS_FILE", ROOT / "policies" / "access.yaml"))
# Three different families vote. qwen3-vl:4b was tried and dropped: it reasons past any token cap.
DEFAULT_ENSEMBLE = "qwen3.5:4b,gpt-oss:20b,granite4:3b"  # Apache-2.0 models
DOCS_PORT, TOOLS_PORT, LEGACY_PORT = 8101, 8102, 8200


def secret(name: str, env: str) -> bytes:
    """A shared secret from the environment. The public development value exists only when ENV is
    explicitly `local`: an unset ENV is not local (same rule as the reader role's password)."""
    value = os.environ.get(name)
    if value:
        return value.encode()
    if env != "local" or os.environ.get("ENV") != "local":
        raise RuntimeError(f"{name} must be set unless ENV is explicitly local")
    return f"local-{name.lower()}".encode()


def ticket_system() -> TicketSystem:
    url = os.environ.get("LEGACY_URL", f"http://127.0.0.1:{LEGACY_PORT}")
    return LegacyTicketClient(url, timeout=float(os.environ.get("LEGACY_TIMEOUT_SECONDS", "5")))


def search_documents(
    adapters: Adapters, collection: str, guardrails: GuardrailEngine, audit: AuditLog
) -> SearchDocuments:
    return SearchDocuments(
        embedder=adapters.embedder, index=adapters.index, collection=collection,
        guardrails=guardrails, access=load_access(ACCESS), audit=audit,
    )  # fmt: skip


def event_publisher(env: str) -> EventPublisher:
    if env == "local":
        return InMemoryEventPublisher()
    return EventBridgePublisher(boto3.client("events"), os.environ["EVENT_BUS_NAME"])


def _voters(env: str) -> dict[str, LLMProvider]:
    """One provider per ensemble model: specialised models vote on the compliance verdict."""
    if env == "local":
        ids = os.environ.get("ENSEMBLE_MODELS", DEFAULT_ENSEMBLE).split(",")
        host = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
        timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", "120"))
        return {m: OllamaChat(host, m, timeout=timeout) for m in ids}
    ids = os.environ["BEDROCK_ENSEMBLE_MODEL_IDS"].split(",")
    runtime = boto3.client("bedrock-runtime")
    return {m: BedrockConverse(runtime, m) for m in ids}


def _models(env: str) -> tuple[Callable[[str], Model], Callable[[str], SessionManager]]:
    if env == "local":
        models = ollama_models(
            os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
            os.environ.get("AGENT_MODEL", "qwen3.5:4b"),
            timeout=float(os.environ.get("LLM_TIMEOUT_SECONDS", "180")),
        )
        sessions = Path(os.environ.get("AGENT_SESSIONS_DIR", ROOT / ".local" / "agent-sessions"))
        return models, file_sessions(sessions)
    return (
        bedrock_models(os.environ["BEDROCK_AGENT_MODEL_ID"]),
        s3_sessions(os.environ["AGENT_SESSIONS_BUCKET"]),
    )


def review_service(
    env: str, *, chat: LLMProvider, prompts: PromptRegistry, guardrails: GuardrailEngine,
    audit: AuditLog,
) -> ReviewService:  # fmt: skip
    """The agent runtime (Strands: Ollama locally, Bedrock on AWS) behind the review use cases."""
    models, sessions = _models(env)
    gate = ToolGate(guardrails=guardrails, audit=audit, secret=secret("APPROVAL_SECRET", env))
    classify = ClassifyCompliance(voters=_voters(env), prompts=prompts, guardrails=guardrails)
    draft = DraftFinding(llm=chat, prompts=prompts, guardrails=guardrails)
    runtime = StrandsAgentRuntime(
        model_for=models, gate=gate, classify=classify.execute, draft=draft.execute,
        docs_url=os.environ.get("MCP_DOCS_URL", f"http://127.0.0.1:{DOCS_PORT}/mcp"),
        tools_url=os.environ.get("MCP_TOOLS_URL", f"http://127.0.0.1:{TOOLS_PORT}/mcp"),
        role=os.environ.get("AGENT_ROLE", "compliance-analyst"), prompts=prompts, sessions=sessions,
    )  # fmt: skip
    ttl = float(os.environ.get("APPROVAL_TTL_SECONDS", "3600"))
    return ReviewService(runtime=runtime, audit=audit, approval_ttl_seconds=ttl)


# --- servers ---


def _collection() -> str:
    from genai_platform.composition.api import DEFAULT_COLLECTION  # noqa: PLC0415 - api imports us

    return os.environ.get("ANSWER_COLLECTION", DEFAULT_COLLECTION)


def docs_search_app(env: str) -> Any:
    from genai_platform.presentation.mcp import asgi  # noqa: PLC0415
    from genai_platform.presentation.mcp.docs_search import create_docs_search  # noqa: PLC0415

    adapters = build(env, Path(os.environ.get("CORPUS_DIR", "data/corpus")))
    guardrails, audit = guardrails_and_audit(env)
    return asgi(create_docs_search(search_documents(adapters, _collection(), guardrails, audit)))


def enterprise_tools_app(env: str) -> Any:
    from genai_platform.composition.api import _rag_aws, _rag_local  # noqa: PLC0415
    from genai_platform.presentation.mcp import asgi  # noqa: PLC0415
    from genai_platform.presentation.mcp.enterprise_tools import (  # noqa: PLC0415
        create_enterprise_tools,
    )

    llm, _, prompts, _ = _rag_local() if env == "local" else _rag_aws()
    guardrails, audit = guardrails_and_audit(env)
    sql: AnswerWithSql | None = text_to_sql(env, llm, prompts, guardrails, audit)
    server = create_enterprise_tools(
        sql=sql, tickets=ticket_system(), approval_secret=secret("APPROVAL_SECRET", env)
    )
    return asgi(server)


@contextmanager
def demo_stack(env: str) -> Iterator[tuple[ReviewService, Callable[[], list[dict[str, Any]]], str]]:
    """The demo in one process: legacy mock, both MCP servers and the review service on free local
    ports, with the real models. Yields (service, tickets in the legacy system, chat model)."""
    import httpx  # noqa: PLC0415

    sys.path.insert(0, str(ROOT / "tools"))
    from legacy_mock.app import create_app  # noqa: PLC0415

    from genai_platform.composition.api import _rag_local  # noqa: PLC0415
    from genai_platform.composition.serving import serve  # noqa: PLC0415

    with serve(create_app()) as legacy:
        os.environ["LEGACY_URL"] = legacy
        with serve(docs_search_app(env)) as docs, serve(enterprise_tools_app(env)) as tools:
            os.environ["MCP_DOCS_URL"], os.environ["MCP_TOOLS_URL"] = docs + "/mcp", tools + "/mcp"
            llm, _, prompts, _ = _rag_local()
            guardrails, audit = guardrails_and_audit(env)
            service = review_service(
                env, chat=llm, prompts=prompts, guardrails=guardrails, audit=audit
            )
            yield service, lambda: list(httpx.get(f"{legacy}/tickets", timeout=5).json()), llm.model


def main(argv: list[str]) -> int:
    import argparse  # noqa: PLC0415

    import uvicorn  # noqa: PLC0415

    parser = argparse.ArgumentParser(prog="python -m genai_platform.composition.agents")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, port in (("docs-search", DOCS_PORT), ("enterprise-tools", TOOLS_PORT)):
        server = sub.add_parser(
            name, help=f"serve the {name} MCP server (stateless streamable HTTP)"
        )
        server.add_argument("--port", type=int, default=port)
        server.add_argument("--host", default="127.0.0.1")
    sub.add_parser("legacy-mock", help="serve the slow, flaky legacy ticket mock")
    sub.add_parser(
        "demo", help="compliance review with the real model, approve and deny paths"
    ).add_argument("--attempts", type=int, default=3)
    args = parser.parse_args(argv)
    env = os.environ.get("ENV", "local")
    if args.command == "legacy-mock":
        sys.path.insert(0, str(ROOT / "tools"))
        from legacy_mock.app import create_app  # noqa: PLC0415

        uvicorn.run(create_app(), host="127.0.0.1", port=LEGACY_PORT)
        return 0
    if args.command == "demo":
        from genai_platform.presentation.cli.reviews import demo  # noqa: PLC0415

        return int(demo(lambda: demo_stack(env), args.attempts))
    app = docs_search_app(env) if args.command == "docs-search" else enterprise_tools_app(env)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
