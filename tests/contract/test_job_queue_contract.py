"""Oracle (4) JobQueue: the Postgres queue (SKIP LOCKED) and SQS hand out each job once."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import boto3
import pytest
from moto import mock_aws

from genai_platform.application.ports import JobQueue
from genai_platform.infrastructure.aws.sqs import SqsJobQueue
from genai_platform.infrastructure.local.pgqueue import PostgresJobQueue


@pytest.fixture(params=["postgres", "sqs"])
def queue(request: pytest.FixtureRequest, aws_env: None) -> Iterator[JobQueue]:
    if request.param == "postgres":
        yield PostgresJobQueue(request.getfixturevalue("database_url"), f"q{uuid.uuid4().hex}")
    else:
        with mock_aws():
            sqs = boto3.client("sqs", region_name="us-east-1")
            url = sqs.create_queue(QueueName="ingest", Attributes={"VisibilityTimeout": "60"})
            yield SqsJobQueue(sqs, url["QueueUrl"])


def test_empty_queue_has_nothing_to_claim(queue: JobQueue) -> None:
    assert queue.claim() is None


def test_each_job_is_claimed_once_until_completed(queue: JobQueue) -> None:
    queue.enqueue({"uri": "files/a.md"})
    queue.enqueue({"uri": "files/b.md"})
    first, second = queue.claim(), queue.claim()
    assert first is not None and second is not None
    assert {first.payload["uri"], second.payload["uri"]} == {"files/a.md", "files/b.md"}
    assert queue.claim() is None, "claimed jobs are invisible to other workers"
    queue.complete(first)
    queue.complete(second)
    assert queue.claim() is None


def test_failed_job_comes_back(queue: JobQueue) -> None:
    queue.enqueue({"uri": "files/a.md"})
    job = queue.claim()
    assert job is not None
    queue.fail(job)
    again = queue.claim()
    assert again is not None and again.payload == {"uri": "files/a.md"}
    queue.complete(again)
    assert queue.claim() is None
