"""JobQueue on Amazon SQS: the visibility timeout plays the role of the Postgres lease."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from genai_platform.application.ports import Job


class SqsJobQueue:
    def __init__(self, client: Any, queue_url: str, visibility_timeout: int = 600) -> None:
        self._sqs, self._url, self._timeout = client, queue_url, visibility_timeout

    def enqueue(self, payload: Mapping[str, str]) -> str:
        return str(
            self._sqs.send_message(QueueUrl=self._url, MessageBody=json.dumps(dict(payload)))[
                "MessageId"
            ]
        )

    def claim(self) -> Job | None:
        messages = self._sqs.receive_message(
            QueueUrl=self._url,
            MaxNumberOfMessages=1,
            VisibilityTimeout=self._timeout,
            WaitTimeSeconds=0,
            MessageSystemAttributeNames=["ApproximateReceiveCount"],
        ).get("Messages", [])
        if not messages:
            return None
        m = messages[0]
        attempts = int(m.get("Attributes", {}).get("ApproximateReceiveCount", "1"))
        return Job(m["ReceiptHandle"], json.loads(m["Body"]), attempts)

    def complete(self, job: Job) -> None:
        self._sqs.delete_message(QueueUrl=self._url, ReceiptHandle=job.id)

    def fail(self, job: Job) -> None:
        self._sqs.change_message_visibility(
            QueueUrl=self._url, ReceiptHandle=job.id, VisibilityTimeout=0
        )
