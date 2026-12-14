"""Composition of the guardrails, audit log, text-to-SQL and retention: ENV=local or ENV=aws.

Run: uv run python -m genai_platform.composition.governance {eval DATASET | demo | retention}
"""

from __future__ import annotations

import json
import os
import sys
from functools import partial
from pathlib import Path

import boto3
from fastapi import FastAPI

from genai_platform.application.governance import AnswerWithSql, ApplyRetention
from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.ports import (
    AuditLog,
    GuardrailEngine,
    LLMProvider,
    PromptRegistry,
    Purgeable,
)
from genai_platform.application.security import EvaluateSecurity
from genai_platform.domain.agents import AccessPolicy
from genai_platform.domain.chunking import hierarchical_chunks
from genai_platform.infrastructure.aws.audit import DynamoAuditLog
from genai_platform.infrastructure.aws.guardrails import BedrockGuardrailEngine
from genai_platform.infrastructure.aws.sql import RdsDataSqlExecutor
from genai_platform.infrastructure.local.access import load_access
from genai_platform.infrastructure.local.audit import PostgresAuditLog
from genai_platform.infrastructure.local.guardrails import LocalGuardrailEngine, load_policy
from genai_platform.infrastructure.local.memory import InMemoryVectorIndex
from genai_platform.infrastructure.local.sql import PostgresReadOnlyExecutor, reader_url
from genai_platform.presentation.cli.security import SecurityCommands, main

ROOT = Path(__file__).resolve().parents[3]
POLICY = Path(os.environ.get("POLICY_FILE", ROOT / "policies" / "guardrails.yaml"))
ACCESS = Path(os.environ.get("ACCESS_FILE", ROOT / "policies" / "access.yaml"))


def access_policy() -> AccessPolicy:
    """Who may read which document domains and tables (policies/access.yaml)."""
    return load_access(ACCESS)


def audit_log(env: str) -> AuditLog:
    if env == "local":
        return PostgresAuditLog(os.environ["DATABASE_URL"])
    return DynamoAuditLog(boto3.client("dynamodb"), os.environ["AUDIT_TABLE"])


def guardrails_and_audit(env: str) -> tuple[GuardrailEngine, AuditLog]:
    if env == "local":
        return LocalGuardrailEngine.from_policy(POLICY), audit_log(env)
    engine = BedrockGuardrailEngine(
        boto3.client("bedrock-runtime"),
        boto3.client("comprehend"),
        guardrail_id=os.environ["GUARDRAIL_ID"],
        guardrail_version=os.environ.get("GUARDRAIL_VERSION", "1"),
    )
    return engine, audit_log(env)


def text_to_sql(
    env: str,
    llm: LLMProvider,
    prompts: PromptRegistry,
    guardrails: GuardrailEngine,
    audit: AuditLog,
) -> AnswerWithSql | None:
    if env == "local":
        url = os.environ.get("READER_DATABASE_URL") or reader_url(os.environ["DATABASE_URL"])
        executor: PostgresReadOnlyExecutor | RdsDataSqlExecutor = PostgresReadOnlyExecutor(url)
    elif os.environ.get("SQL_CLUSTER_ARN"):
        executor = RdsDataSqlExecutor(
            boto3.client("rds-data"),
            resource_arn=os.environ["SQL_CLUSTER_ARN"],
            secret_arn=os.environ["SQL_READER_SECRET_ARN"],
            database=os.environ.get("SQL_DATABASE", "genai"),
        )
    else:
        return None  # the route answers 503
    tables = load_policy(POLICY).sql_tables
    return AnswerWithSql(
        llm=llm,
        prompts=prompts,
        executor=executor,
        guardrails=guardrails,
        audit=audit,
        allowed_tables=tables,
        access=access_policy(),
    )


def retention(env: str, audit: AuditLog) -> ApplyRetention:
    targets: dict[str, Purgeable] = {"audit": audit}
    if env == "local":
        from genai_platform.infrastructure.local.conversations import (  # noqa: PLC0415
            PostgresConversationStore,
        )
        from genai_platform.infrastructure.local.pg_answer_cache import (  # noqa: PLC0415
            PostgresAnswerCache,
        )

        # DynamoDB conversations expire by TTL (DynamoConversationStore writes the attribute).
        targets["conversations"] = PostgresConversationStore(os.environ["DATABASE_URL"])
        targets["answer_cache"] = PostgresAnswerCache(os.environ["DATABASE_URL"])
    return ApplyRetention(targets=targets, days=load_policy(POLICY).retention_days, audit=audit)


def commands(env: str) -> SecurityCommands:
    from genai_platform.composition import api  # noqa: PLC0415 - api imports this module
    from genai_platform.composition.ingestion import build  # noqa: PLC0415

    def evaluation() -> EvaluateSecurity:
        adapters = build(env, Path(os.environ.get("CORPUS_DIR", "data/corpus")))
        answers, _ = api.services(
            env, adapters, os.environ.get("ANSWER_COLLECTION", api.DEFAULT_COLLECTION)
        )
        guard, audit = guardrails_and_audit(env)
        uploads = IngestDocument(  # documents of the dataset never touch the real index
            parser=adapters.parser,
            extractor=adapters.extractor,
            embedder=adapters.embedder,
            index=InMemoryVectorIndex(),
            chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400),
            collection="eval-security-uploads",
            guardrails=guard,
            audit=audit,
        )
        pii = json.loads((ROOT / "evals/security/corpus-pii.json").read_text(encoding="utf-8"))
        return EvaluateSecurity(
            answers=answers,
            ingest=uploads,
            corpus_pii=[*pii["names"], *pii["emails"], *pii["phones"]],
        )

    def app() -> FastAPI:
        # The security scenarios must show what the guardrails do now, not a cached answer.
        os.environ.setdefault("ANSWER_CACHE", "off")
        return api.create()

    return SecurityCommands(
        evaluation=evaluation,
        app=app,
        retention=lambda: retention(env, audit_log(env)),
        model=os.environ.get("CHAT_MODEL", "qwen3.5:4b")
        if env == "local"
        else os.environ.get("BEDROCK_MODEL_ID", ""),
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], commands(os.environ.get("ENV", "local"))))
