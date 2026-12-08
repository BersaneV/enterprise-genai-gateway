"""Bedrock adapters turn AWS failures into the ports' errors (Stubber, no AWS call)."""

from __future__ import annotations

import boto3
import pytest
from botocore.stub import Stubber

from genai_platform.application.ports import LLMError, LLMTimeoutError
from genai_platform.infrastructure.aws.bedrock import BedrockPromptRegistry, BedrockReranker

ARN = "arn:aws:bedrock:us-west-2::foundation-model/cohere.rerank-v3-5:0"
SUMMARY = {
    "name": "rag-answer",
    "id": "PROMPT12345",
    "arn": "arn:aws:bedrock:us-east-1:123456789012:prompt/PROMPT12345",
    "createdAt": "2026-12-08T00:00:00Z",
    "updatedAt": "2026-12-08T00:00:00Z",
}


def _client(service: str) -> object:
    return boto3.client(
        service,
        region_name="us-west-2",
        aws_access_key_id="x",
        aws_secret_access_key="x",  # noqa: S106 - offline fake
    )


@pytest.mark.parametrize(
    ("code", "error"),
    [("ThrottlingException", LLMError), ("ModelTimeoutException", LLMTimeoutError)],
)
def test_rerank_failures_are_llm_errors(code: str, error: type[Exception]) -> None:
    client = _client("bedrock-agent-runtime")
    with Stubber(client) as stub:
        stub.add_client_error("rerank", service_error_code=code, http_status_code=429)
        with pytest.raises(error):
            BedrockReranker(client, ARN).rerank("q", ["a", "b"], 1)


def test_prompt_versions_are_read_across_pages_and_missing_ones_are_key_errors() -> None:
    client = _client("bedrock-agent")
    with Stubber(client) as stub:
        stub.add_response(
            "list_prompts",
            {"promptSummaries": [{**SUMMARY, "version": "1"}], "nextToken": "t"},
            {"promptIdentifier": "PROMPT12345"},
        )
        stub.add_response(
            "list_prompts",
            {"promptSummaries": [{**SUMMARY, "version": "12"}]},
            {"promptIdentifier": "PROMPT12345", "nextToken": "t"},
        )
        stub.add_client_error(
            "get_prompt",
            service_error_code="ResourceNotFoundException",
            http_status_code=404,
            expected_params={"promptIdentifier": "PROMPT12345", "promptVersion": "12"},
        )
        with pytest.raises(KeyError, match="version 12"):
            BedrockPromptRegistry(client, {"rag-answer": "PROMPT12345"}).get("rag-answer")
        stub.assert_no_pending_responses()


def test_prompt_without_a_chat_template_is_a_key_error() -> None:
    client = _client("bedrock-agent")
    text_variant = {
        "name": "v",
        "templateType": "TEXT",
        "templateConfiguration": {"text": {"text": "hi"}},
    }
    with Stubber(client) as stub:
        stub.add_response(
            "get_prompt",
            {**SUMMARY, "version": "1", "defaultVariant": "v", "variants": [text_variant]},
            {"promptIdentifier": "PROMPT12345", "promptVersion": "1"},
        )
        with pytest.raises(KeyError, match="no CHAT template"):
            BedrockPromptRegistry(client, {"rag-answer": "PROMPT12345"}).get("rag-answer", "1")
