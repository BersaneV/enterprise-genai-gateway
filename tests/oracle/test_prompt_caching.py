"""Oracle (5b, Bedrock prompt caching): with the flag on, the Converse request on the wire carries a
cache point after the system prompt; with it off it does not. No call to AWS (botocore Stubber)."""

from __future__ import annotations

from typing import Any

import boto3
import pytest
from botocore.stub import Stubber

from genai_platform.domain.answers import Message
from genai_platform.infrastructure.aws.bedrock import BedrockConverse, BedrockProviders

MODEL = "amazon.nova-lite-v1:0"
CACHE_POINT = {"cachePoint": {"type": "default"}}


def response(**usage: int) -> dict[str, Any]:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": "ok"}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 7, "outputTokens": 2, "totalTokens": 9, **usage},
        "metrics": {"latencyMs": 1},
    }


def request(system: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "modelId": MODEL,
        "messages": [{"role": "user", "content": [{"text": "q"}]}],
        "system": system,
        "inferenceConfig": {"maxTokens": 100, "temperature": 0.0},
    }


@pytest.mark.parametrize(
    ("flag", "system"),
    [(True, [{"text": "s"}, CACHE_POINT]), (False, [{"text": "s"}])],
)
def test_the_cache_point_follows_the_flag(aws_env: None, flag: bool, system: list[dict[str, Any]]) -> None:  # fmt: skip
    client = boto3.client("bedrock-runtime")
    with Stubber(client) as stub:
        stub.add_response("converse", response(), request(system))
        provider = BedrockProviders(client, prompt_caching=flag).provider(MODEL)
        provider.complete([Message("user", "q")], system="s", max_tokens=100)
        stub.assert_no_pending_responses()


def test_tokens_read_from_and_written_to_the_prompt_cache_are_counted(aws_env: None) -> None:
    client = boto3.client("bedrock-runtime")
    with Stubber(client) as stub:
        stub.add_response("converse", response(cacheReadInputTokens=1000, cacheWriteInputTokens=50))
        done = BedrockConverse(client, MODEL, prompt_caching=True).complete(
            [Message("user", "q")], system="s", max_tokens=100
        )
    assert (done.input_tokens, done.output_tokens) == (1057, 2)
