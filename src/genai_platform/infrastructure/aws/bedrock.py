"""Amazon Bedrock adapters: Converse / ConverseStream (LLMProvider), Rerank (Reranker) and
Prompt Management (PromptRegistry). The client is injected; tests use Stubber, never AWS."""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from typing import Any

from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    ReadTimeoutError,
)

from genai_platform.application.ports import Completion, LLMError, LLMTimeoutError
from genai_platform.domain.answers import Message, PromptTemplate

TIMEOUT_CODES = {"ModelTimeoutException", "RequestTimeout", "RequestTimeoutException"}


def _llm_error(model: str, error: Exception) -> LLMError:
    if isinstance(error, ReadTimeoutError | ConnectTimeoutError):
        return LLMTimeoutError(f"{model}: {error}")
    if isinstance(error, ClientError) and error.response["Error"]["Code"] in TIMEOUT_CODES:
        return LLMTimeoutError(f"{model}: {error}")
    return LLMError(f"{model}: {error}")


CROSS_REGION_PREFIXES = ("us", "eu", "apac", "us-gov", "global")


def inference_profile_id(model_id: str, prefix: str) -> str:
    """The cross-Region inference profile id of a foundation model (`us.amazon.nova-lite-v1:0` for
    `amazon.nova-lite-v1:0`): Bedrock then serves the request from whichever Region of the
    geography has capacity. An id that already is a profile or an ARN is left alone."""
    if prefix not in CROSS_REGION_PREFIXES:
        raise ValueError(f"inference profile prefix must be one of {CROSS_REGION_PREFIXES}")
    if model_id.startswith("arn:") or model_id.split(".", 1)[0] in CROSS_REGION_PREFIXES:
        return model_id
    return f"{prefix}.{model_id}"


class BedrockProviders:
    """ProviderRegistry on Bedrock: a catalog model is a Bedrock model id, called through its
    cross-Region inference profile when a prefix is configured."""

    def __init__(
        self,
        client: Any,
        *,
        inference_profile_prefix: str | None = None,
        prompt_caching: bool = False,
    ) -> None:
        self._client, self._prefix = client, inference_profile_prefix
        self._caching = prompt_caching
        self._providers: dict[str, BedrockConverse] = {}

    def provider(self, model: str) -> BedrockConverse:
        if model not in self._providers:
            target = inference_profile_id(model, self._prefix) if self._prefix else model
            self._providers[model] = BedrockConverse(
                self._client, target, prompt_caching=self._caching
            )
        return self._providers[model]


class BedrockConverse:
    """Converse API: one request schema for every Bedrock chat model (messages + system blocks).

    With `prompt_caching`, a cache point follows the system prompt, so Bedrock may reuse that prefix
    between calls (only above the model's minimum prefix size, and only on models that support it).
    """

    def __init__(self, client: Any, model_id: str, *, prompt_caching: bool = False) -> None:
        self._bedrock, self.model = client, model_id
        self._cache_point = [{"cachePoint": {"type": "default"}}] if prompt_caching else []

    def _request(
        self, messages: Sequence[Message], system: str, max_tokens: int, temperature: float
    ) -> dict[str, Any]:
        return {
            "modelId": self.model,
            "messages": [{"role": m.role, "content": [{"text": m.content}]} for m in messages],
            "system": [{"text": system}, *self._cache_point],
            "inferenceConfig": {"maxTokens": max_tokens, "temperature": temperature},
        }

    def complete(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Completion:
        try:
            out = self._bedrock.converse(**self._request(messages, system, max_tokens, temperature))
        except (ClientError, BotoCoreError) as error:
            raise _llm_error(self.model, error) from error
        text = "".join(b.get("text", "") for b in out["output"]["message"]["content"])
        usage = out.get("usage", {})
        # inputTokens leaves out what was read from or written to the prompt cache.
        sent = ("inputTokens", "cacheReadInputTokens", "cacheWriteInputTokens")
        return Completion(
            text,
            sum(int(usage.get(k, 0)) for k in sent),
            int(usage.get("outputTokens", 0)),
            out["stopReason"],
        )

    def stream(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Generator[str, None, str | None]:
        stop = None
        try:
            out = self._bedrock.converse_stream(
                **self._request(messages, system, max_tokens, temperature)
            )
            for event in out["stream"]:
                if text := event.get("contentBlockDelta", {}).get("delta", {}).get("text"):
                    yield str(text)
                for key, value in event.items():
                    if key.endswith("Exception"):  # in-stream error events
                        raise LLMError(f"{self.model}: {key}: {value.get('message', '')}")
                stop = event.get("messageStop", {}).get("stopReason", stop)
        except (ClientError, BotoCoreError) as error:
            raise _llm_error(self.model, error) from error
        return stop


class BedrockReranker:
    """Bedrock Rerank (bedrock-agent-runtime) with a reranking model such as Cohere Rerank 3.5."""

    def __init__(self, client: Any, model_arn: str) -> None:
        self._agent, self._model_arn = client, model_arn

    def rerank(self, query: str, passages: Sequence[str], top_k: int) -> list[tuple[int, float]]:
        if not passages:
            return []
        try:
            out = self._rerank(query, passages, top_k)
        except (ClientError, BotoCoreError) as error:  # a failed model call, like generation
            raise _llm_error(self._model_arn, error) from error
        ranked = [(int(r["index"]), float(r["relevanceScore"])) for r in out["results"]]
        return sorted(ranked, key=lambda pair: -pair[1])[:top_k]

    def _rerank(self, query: str, passages: Sequence[str], top_k: int) -> Any:
        return self._agent.rerank(
            queries=[{"type": "TEXT", "textQuery": {"text": query}}],
            sources=[
                {
                    "type": "INLINE",
                    "inlineDocumentSource": {"type": "TEXT", "textDocument": {"text": p}},
                }
                for p in passages
            ],
            rerankingConfiguration={
                "type": "BEDROCK_RERANKING_MODEL",
                "bedrockRerankingConfiguration": {
                    "numberOfResults": min(top_k, len(passages)),
                    "modelConfiguration": {"modelArn": self._model_arn},
                },
            },
        )


class BedrockPromptRegistry:
    """Bedrock Prompt Management: a prompt id per name; versions are immutable snapshots.

    shortcut: no approval field in Prompt Management, so a published numbered version counts as
    approved (DRAFT is never served); upgrade by tagging versions when approvals live in AWS.
    """

    def __init__(self, client: Any, prompt_ids: Mapping[str, str]) -> None:
        self._agent, self._ids = client, prompt_ids

    def get(self, name: str, version: str | None = None) -> PromptTemplate:
        if name not in self._ids:
            raise KeyError(f"no prompt named {name!r}")
        try:
            if version is None:
                pages = self._agent.get_paginator("list_prompts").paginate(
                    promptIdentifier=self._ids[name]
                )
                numbered = [
                    p["version"]
                    for page in pages
                    for p in page["promptSummaries"]
                    if p["version"] != "DRAFT"
                ]
                if not numbered:
                    raise KeyError(f"no published version of {name!r}")
                version = max(numbered, key=int)
            out = self._agent.get_prompt(promptIdentifier=self._ids[name], promptVersion=version)
        except ClientError as error:
            if error.response["Error"]["Code"] == "ResourceNotFoundException":
                raise KeyError(f"{name!r} version {version}: {error}") from error
            raise
        variant = next((v for v in out["variants"] if v["name"] == out["defaultVariant"]), None)
        chat = (variant or {}).get("templateConfiguration", {}).get("chat")
        user = next((m for m in (chat or {}).get("messages", []) if m["role"] == "user"), None)
        if chat is None or user is None:
            raise KeyError(f"{name!r} version {version}: no CHAT template with a user message")
        variables = tuple(v["name"] for v in chat.get("inputVariables", []))
        return PromptTemplate(
            name=name,
            version=str(out["version"]),
            system="\n".join(b["text"] for b in chat.get("system", []) if "text" in b),
            template=_from_mustache("".join(b.get("text", "") for b in user["content"]), variables),
            approved_by="bedrock-prompt-management",
            variables=variables,
        )


def _from_mustache(text: str, variables: Sequence[str]) -> str:
    """Prompt Management writes {{var}}; the domain template uses str.format ({var}, {{ }})."""
    for var in variables:
        text = text.replace("{{" + var + "}}", "\x00" + var + "\x01")
    text = text.replace("{", "{{").replace("}", "}}")
    return text.replace("\x00", "{").replace("\x01", "}")
