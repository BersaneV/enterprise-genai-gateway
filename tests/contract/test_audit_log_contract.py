"""AuditLog contract: memory, Postgres and DynamoDB (moto) record events in order per subject, keep
reason and JSON detail, and purge what is older than an instant."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import boto3
import pytest
from moto import mock_aws

from genai_platform.application.ports import AuditLog
from genai_platform.domain.governance import AuditEvent
from genai_platform.infrastructure.aws.audit import DynamoAuditLog
from genai_platform.infrastructure.local.audit import PostgresAuditLog
from genai_platform.infrastructure.local.memory import InMemoryAuditLog
from genai_platform.infrastructure.local.postgres import connect


@pytest.fixture(params=["memory", "postgres", "dynamodb"])
def audit(request: pytest.FixtureRequest) -> Iterator[AuditLog]:
    if request.param == "memory":
        yield InMemoryAuditLog()
    elif request.param == "postgres":
        url = request.getfixturevalue("database_url")
        yield PostgresAuditLog(url)
        db = connect(url)
        db.run("DELETE FROM audit_events WHERE subject LIKE 'contract-%'")
        db.close()
    else:
        request.getfixturevalue("aws_env")
        with mock_aws():
            client = boto3.client("dynamodb", region_name="us-east-1")
            client.create_table(
                TableName="audit",
                KeySchema=[{"AttributeName": "subject", "KeyType": "HASH"}, {"AttributeName": "seq", "KeyType": "RANGE"}],
                AttributeDefinitions=[{"AttributeName": "subject", "AttributeType": "S"}, {"AttributeName": "seq", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )  # fmt: skip
            yield DynamoAuditLog(client, "audit")


def test_events_are_kept_in_order_per_subject(audit: AuditLog) -> None:
    a, b = f"contract-{uuid.uuid4().hex}", f"contract-{uuid.uuid4().hex}"
    assert audit.find(a) == []
    audit.record(AuditEvent("input_blocked", a, "prompt_injection: classifier", {"score": 0.99}))
    audit.record(AuditEvent("answer", a, "", {"links": [{"doc_id": "d.md", "version": "1"}]}))
    audit.record(AuditEvent("answer", b))
    events = audit.find(a)
    assert [e.kind for e in events] == ["input_blocked", "answer"]
    assert events[0].reason == "prompt_injection: classifier" and events[0].detail == {"score": 0.99}
    assert events[1].detail["links"][0]["version"] == "1"
    assert all(e.at is not None for e in events)


def test_purge_removes_only_older_events(audit: AuditLog) -> None:
    subject = f"contract-{uuid.uuid4().hex}"
    old = datetime.now(UTC) - timedelta(days=400)
    audit.record(AuditEvent("answer", subject, "old", at=old))
    audit.record(AuditEvent("answer", subject, "new"))
    assert audit.purge(datetime.now(UTC) - timedelta(days=365)) >= 1
    assert [e.reason for e in audit.find(subject)] == ["new"]
