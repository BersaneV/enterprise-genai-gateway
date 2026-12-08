"""ConversationStore contract: memory, Postgres and DynamoDB (moto) keep messages in order, per
conversation, with the prompt version of each answer, and return the last `limit` messages."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import boto3
import pytest
from moto import mock_aws

from genai_platform.application.ports import ConversationStore
from genai_platform.domain.answers import Message
from genai_platform.infrastructure.aws.dynamodb import DynamoConversationStore
from genai_platform.infrastructure.local.conversations import PostgresConversationStore
from genai_platform.infrastructure.local.memory import InMemoryConversationStore
from genai_platform.infrastructure.local.postgres import connect


@pytest.fixture(params=["memory", "postgres", "dynamodb"])
def store(request: pytest.FixtureRequest) -> Iterator[ConversationStore]:
    if request.param == "memory":
        yield InMemoryConversationStore()
    elif request.param == "postgres":
        url = request.getfixturevalue("database_url")
        yield PostgresConversationStore(url)
        db = connect(url)
        db.run("DELETE FROM conversation_messages WHERE conversation_id LIKE 'contract-%'")
        db.close()
    else:
        request.getfixturevalue("aws_env")
        with mock_aws():
            client = boto3.client("dynamodb", region_name="us-east-1")
            client.create_table(
                TableName="conversations",
                KeySchema=[{"AttributeName": "conversation_id", "KeyType": "HASH"},
                           {"AttributeName": "seq", "KeyType": "RANGE"}],
                AttributeDefinitions=[{"AttributeName": "conversation_id", "AttributeType": "S"},
                                      {"AttributeName": "seq", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )  # fmt: skip
            yield DynamoConversationStore(client, "conversations")


def test_history_is_ordered_per_conversation(store: ConversationStore) -> None:
    a, b = f"contract-{uuid.uuid4().hex}", f"contract-{uuid.uuid4().hex}"
    assert store.history(a) == []
    store.append(a, [Message("user", "What is AC-7?"), Message("assistant", "Lockout [1].", "rag-answer@1.0.0")])
    store.append(b, [Message("user", "Other conversation")])
    store.append(a, [Message("user", "And after?"), Message("assistant", "Locked [1].", "rag-answer@1.0.0")])
    assert [m.content for m in store.history(a)] == ["What is AC-7?", "Lockout [1].", "And after?", "Locked [1]."]
    assert store.history(a)[1] == Message("assistant", "Lockout [1].", "rag-answer@1.0.0")
    assert store.history(a)[0].prompt is None
    assert [m.content for m in store.history(a, limit=2)] == ["And after?", "Locked [1]."]
    assert [m.content for m in store.history(b)] == ["Other conversation"]
