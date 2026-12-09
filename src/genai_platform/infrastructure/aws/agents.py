"""AWS pieces of the Strands runtime: Bedrock models (Converse API) and sessions kept in S3."""

from __future__ import annotations

from collections.abc import Callable, Mapping

import boto3
from strands.models.bedrock import BedrockModel
from strands.models.model import Model
from strands.session.s3_session_manager import S3SessionManager
from strands.session.session_manager import SessionManager

DEFAULT_ROLE = "default"


def bedrock_models(
    models: str | Mapping[str, str],
    *,
    session: boto3.Session | None = None,
    region: str | None = None,
    max_tokens: int = 2048,
) -> Callable[[str], Model]:
    """`role -> Model`. `models` is one model id, or role -> id with an optional `default`."""
    by_role = {DEFAULT_ROLE: models} if isinstance(models, str) else dict(models)

    def factory(role: str) -> Model:
        return BedrockModel(
            boto_session=session or boto3.Session(region_name=region),
            model_id=by_role.get(role) or by_role[DEFAULT_ROLE],
            temperature=0.0,
            max_tokens=max_tokens,
        )

    return factory


def s3_sessions(
    bucket: str, prefix: str = "agent-sessions/", *, session: boto3.Session | None = None
) -> Callable[[str], SessionManager]:
    """`session id -> SessionManager` persisting the conversation as objects in `bucket`."""
    return lambda session_id: S3SessionManager(
        session_id=session_id, bucket=bucket, prefix=prefix, boto_session=session
    )
