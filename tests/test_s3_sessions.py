# ruff: noqa: PT018, E501
"""Slice 4 review: the AWS session memory (S3SessionManager) stores the conversation as objects and the
next run of the same session sees it (moto; no AWS call)."""

from __future__ import annotations

import boto3
from doubles_agents import Say, ScriptedModel, stack
from moto import mock_aws

from genai_platform.domain.agents import Limits, ReviewTask
from genai_platform.infrastructure.aws.agents import s3_sessions

BUCKET = "agent-sessions-test"


def _task(run_id: str, session: str) -> ReviewTask:
    return ReviewTask(run_id, session, "Does the password standard meet control AC-7?", Limits())


def test_a_session_kept_in_s3_is_remembered_by_the_next_run(aws_env: None) -> None:
    with mock_aws(), stack() as s:
        session = boto3.Session(region_name="us-east-1")
        s3 = session.client("s3")
        s3.create_bucket(Bucket=BUCKET)
        sessions = s3_sessions(BUCKET, "agents/", session=session)

        first = {"supervisor": ScriptedModel([Say("The standard does not meet AC-7.")])}
        s.runtime(first, sessions=sessions).start(_task("r1", "sess-a"))
        keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
        assert keys and all(k.startswith("agents/") and "sess-a" in k for k in keys)

        second = {"supervisor": ScriptedModel([Say("As before.")])}
        s.runtime(second, sessions=sessions).start(_task("r2", "sess-a"))
        seen = str(second["supervisor"].calls[0])
        assert "The standard does not meet AC-7." in seen

        other = {"supervisor": ScriptedModel([Say("Fresh.")])}
        s.runtime(other, sessions=sessions).start(_task("r3", "sess-b"))
        assert "The standard does not meet AC-7." not in str(other["supervisor"].calls[0])
