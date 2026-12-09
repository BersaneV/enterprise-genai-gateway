"""Composition root of the HTTP API: ENV=local (default) or ENV=aws picks the adapters.

Run locally:  uv run uvicorn --factory genai_platform.composition.api:create --port 8000
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import boto3
from botocore.config import Config
from fastapi import FastAPI

from genai_platform.application.governance import AnswerWithSql
from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.ports import (
    AuditLog,
    ConversationStore,
    GuardrailEngine,
    LLMProvider,
    PromptRegistry,
    Reranker,
)
from genai_platform.application.rag import AnswerQuestion
from genai_platform.composition.agents import event_publisher, review_service, secret
from genai_platform.composition.gateway import GatewayStack, gateway_stack
from genai_platform.composition.governance import (
    access_policy,
    guardrails_and_audit,
    text_to_sql,
)
from genai_platform.composition.ingestion import STRATEGIES, Adapters, build
from genai_platform.infrastructure.aws.bedrock import (
    BedrockConverse,
    BedrockPromptRegistry,
    BedrockReranker,
)
from genai_platform.infrastructure.aws.dynamodb import DynamoConversationStore
from genai_platform.infrastructure.local.conversations import PostgresConversationStore
from genai_platform.infrastructure.local.ollama_chat import OllamaChat
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.infrastructure.local.rerankers import FastembedReranker
from genai_platform.presentation.api.app import create_app

# Hierarchical chunks had the best MRR in the slice 1 retrieval report (0.92 at k=5).
DEFAULT_COLLECTION = "corpus-hierarchical"
ROOT = Path(__file__).resolve().parents[3]


def _rag_local() -> tuple[LLMProvider, Reranker, PromptRegistry, ConversationStore]:
    return (
        OllamaChat(
            os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
            os.environ.get("CHAT_MODEL", "qwen3.5:4b"),
            timeout=float(os.environ.get("LLM_TIMEOUT_SECONDS", "120")),
        ),
        FastembedReranker(os.environ.get("RERANK_MODEL", "Xenova/ms-marco-MiniLM-L-6-v2")),
        YamlPromptRegistry(Path(os.environ.get("PROMPTS_DIR", ROOT / "prompts"))),
        PostgresConversationStore(os.environ["DATABASE_URL"]),
    )


def _rag_aws() -> tuple[LLMProvider, Reranker, PromptRegistry, ConversationStore]:
    timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", "60"))
    # Retries live in AnswerQuestion (backoff on timeouts), so botocore makes a single attempt.
    runtime = boto3.client(
        "bedrock-runtime",
        config=Config(read_timeout=timeout, retries={"total_max_attempts": 1}),
    )
    return (
        BedrockConverse(runtime, os.environ.get("BEDROCK_MODEL_ID", "amazon.nova-lite-v1:0")),
        BedrockReranker(boto3.client("bedrock-agent-runtime"), os.environ["RERANK_MODEL_ARN"]),
        BedrockPromptRegistry(
            boto3.client("bedrock-agent"),
            {
                "rag-answer": os.environ["PROMPT_ID_RAG_ANSWER"],
                "query-planner": os.environ["PROMPT_ID_QUERY_PLANNER"],
            },
        ),
        DynamoConversationStore(boto3.client("dynamodb"), os.environ["CONVERSATIONS_TABLE"]),
    )


def services(
    env: str, adapters: Adapters, collection: str
) -> tuple[AnswerQuestion, IngestDocument]:
    answers, ingest, _, _ = _services(env, adapters, collection)
    return answers, ingest


@dataclass
class Services:
    answers: AnswerQuestion
    ingest: IngestDocument
    audit: AuditLog
    sql: AnswerWithSql | None
    llm: LLMProvider
    prompts: PromptRegistry
    guardrails: GuardrailEngine


def _services(
    env: str, adapters: Adapters, collection: str
) -> tuple[AnswerQuestion, IngestDocument, AuditLog, AnswerWithSql | None]:
    s = _build(env, adapters, collection)
    return s.answers, s.ingest, s.audit, s.sql


def _build(env: str, adapters: Adapters, collection: str) -> Services:
    llm, reranker, prompts, conversations = _rag_local() if env == "local" else _rag_aws()
    guardrails, audit = guardrails_and_audit(env)
    answers = AnswerQuestion(
        llm=llm,
        embedder=adapters.embedder,
        index=adapters.index,
        reranker=reranker,
        prompts=prompts,
        conversations=conversations,
        collection=collection,
        guardrails=guardrails,
        audit=audit,
        access=access_policy(),
    )
    ingest = IngestDocument(
        parser=adapters.parser,
        extractor=adapters.extractor,
        embedder=adapters.embedder,
        index=adapters.index,
        # A collection outside the corpus ones (e.g. an isolated e2e run) chunks hierarchically.
        chunker=STRATEGIES.get(collection, STRATEGIES[DEFAULT_COLLECTION]),
        collection=collection,
        guardrails=guardrails,
        audit=audit,
    )
    sql = text_to_sql(env, llm, prompts, guardrails, audit)
    return Services(answers, ingest, audit, sql, llm, prompts, guardrails)


def create() -> FastAPI:
    env = os.environ.get("ENV", "local")
    collection = os.environ.get("ANSWER_COLLECTION", DEFAULT_COLLECTION)
    adapters = build(env, Path(os.environ.get("CORPUS_DIR", "data/corpus")))
    s = _build(env, adapters, collection)
    stack: GatewayStack = gateway_stack(env, s.audit)
    # On AWS the agents and the webhook are opt-in (their routes answer 503 until configured).
    agents = env == "local" or bool(os.environ.get("BEDROCK_AGENT_MODEL_ID"))
    webhooks = env == "local" or bool(os.environ.get("EVENT_BUS_NAME"))
    reviews = (
        review_service(env, chat=s.llm, prompts=s.prompts, guardrails=s.guardrails, audit=s.audit)
        if agents
        else None
    )
    return create_app(
        answers=s.answers,
        ingest=s.ingest,
        audit=s.audit,
        sql=s.sql,
        reviews=reviews,
        events=event_publisher(env) if webhooks else None,
        webhook_secret=secret("LEGACY_WEBHOOK_SECRET", env) if webhooks else None,
        gateway=stack.gateway,
        identity=stack.identity,
        issuer=stack.issuer,
        dev_users=stack.dev_users,
    )


if __name__ == "__main__":
    import sys

    from genai_platform.presentation.cli.answers import main

    env = os.environ.get("ENV", "local")
    adapters = build(env, Path(os.environ.get("CORPUS_DIR", "data/corpus")))
    collection = os.environ.get("ANSWER_COLLECTION", DEFAULT_COLLECTION)
    raise SystemExit(main(sys.argv[1:], services(env, adapters, collection)[0]))
