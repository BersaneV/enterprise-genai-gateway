"""Oracle (2) LLMProvider: Ollama /api/chat and Bedrock Converse take the same messages and give the
same completion, the same token stream and the same errors (timeout vs. any other failure).

Ollama is a local fake HTTP server; Bedrock is botocore's Stubber (Converse) and a wire-level fake of
the ConverseStream event stream. No model and no AWS call.
"""

from __future__ import annotations

import io
import json
import struct
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import boto3
import pytest
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from botocore.exceptions import ReadTimeoutError
from botocore.stub import Stubber

from genai_platform.application.ports import Completion, LLMError, LLMProvider, LLMTimeoutError
from genai_platform.domain.answers import Message
from genai_platform.infrastructure.aws.bedrock import BedrockConverse
from genai_platform.infrastructure.local.ollama_chat import OllamaChat

SYSTEM = "Answer only from the numbered sources."
MESSAGES = [
    Message("user", "What does AC-7 limit?"),
    Message("assistant", "Consecutive invalid logon attempts."),
    Message("user", "And what happens after the limit?"),
]
REPLY = ["The account ", "is locked."]
MAX_TOKENS = 64
OLLAMA_MODEL = "qwen3.5:4b"
BEDROCK_MODEL = "amazon.nova-lite-v1:0"

Factory = Callable[[str], LLMProvider]  # mode: complete | stream | timeout | error


class _FakeOllama(BaseHTTPRequestHandler):
    mode = "ok"

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/api/chat"
        assert body["model"] == OLLAMA_MODEL
        assert body["messages"] == [{"role": "system", "content": SYSTEM}] + [
            {"role": m.role, "content": m.content} for m in MESSAGES
        ]
        assert body["options"]["num_predict"] == MAX_TOKENS and body["options"]["temperature"] == 0
        assert body["think"] is False
        if self.mode == "timeout":
            time.sleep(1.5)
        if self.mode == "error":
            self._send(500, b'{"error":"model runner crashed"}')
            return
        if body["stream"]:
            lines = [{"message": {"role": "assistant", "content": t}, "done": False} for t in REPLY]
            lines.append({"message": {"role": "assistant", "content": ""}, "done": True,
                          "done_reason": "stop", "prompt_eval_count": 21, "eval_count": 4})  # fmt: skip
            self._send(200, b"".join(json.dumps(x).encode() + b"\n" for x in lines), "application/x-ndjson")
        else:
            self._send(200, json.dumps({"message": {"role": "assistant", "content": "".join(REPLY)},
                                        "done": True, "done_reason": "stop",
                                        "prompt_eval_count": 21, "eval_count": 4}).encode())  # fmt: skip

    def _send(self, status: int, payload: bytes, kind: str = "application/json") -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):  # the client already timed out
            pass

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


def _frame(event_type: str, payload: dict[str, Any]) -> bytes:
    """One AWS event-stream message (prelude, string headers, JSON payload, CRCs)."""
    headers = b""
    for key, value in ((":message-type", "event"), (":event-type", event_type), (":content-type", "application/json")):
        k, v = key.encode(), value.encode()
        headers += bytes([len(k)]) + k + bytes([7]) + struct.pack(">H", len(v)) + v
    body = json.dumps(payload).encode()
    prelude = struct.pack(">II", 16 + len(headers) + len(body), len(headers))
    prelude += struct.pack(">I", zlib.crc32(prelude))
    message = prelude + headers + body
    return message + struct.pack(">I", zlib.crc32(message))


class _Raw:
    def __init__(self, data: bytes) -> None:
        self._data = io.BytesIO(data)

    def stream(self, *args: object, **kwargs: object) -> Iterator[bytes]:
        while chunk := self._data.read(32):
            yield chunk

    def read(self, *args: object) -> bytes:
        return self._data.read()


BEDROCK_MESSAGES = [{"role": m.role, "content": [{"text": m.content}]} for m in MESSAGES]
BEDROCK_REQUEST = {
    "modelId": BEDROCK_MODEL,
    "messages": BEDROCK_MESSAGES,
    "system": [{"text": SYSTEM}],
    "inferenceConfig": {"maxTokens": MAX_TOKENS, "temperature": 0.0},
}


def _bedrock(mode: str) -> LLMProvider:
    client = boto3.client("bedrock-runtime", region_name="us-east-1", aws_access_key_id="x",
                          aws_secret_access_key="x", config=Config(retries={"total_max_attempts": 1}))  # fmt: skip
    if mode == "complete":
        stub = Stubber(client)
        stub.add_response("converse", {
            "output": {"message": {"role": "assistant", "content": [{"text": "".join(REPLY)}]}},
            "stopReason": "end_turn", "usage": {"inputTokens": 21, "outputTokens": 4, "totalTokens": 25},
            "metrics": {"latencyMs": 9}}, BEDROCK_REQUEST)  # fmt: skip
        stub.activate()
    elif mode == "stream":
        # The Stubber cannot fake an event stream, so ConverseStream is answered on the wire.
        def stream(request: Any, **_: Any) -> AWSResponse:
            sent = json.loads(request.body)
            assert sent["messages"] == BEDROCK_MESSAGES and sent["system"] == BEDROCK_REQUEST["system"]
            assert sent["inferenceConfig"] == BEDROCK_REQUEST["inferenceConfig"]
            events = [_frame("messageStart", {"role": "assistant"})]
            events += [_frame("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": t}}) for t in REPLY]
            events += [_frame("messageStop", {"stopReason": "end_turn"})]
            return AWSResponse(request.url, 200, {"content-type": "application/vnd.amazon.eventstream"},
                               _Raw(b"".join(events)))  # fmt: skip

        client.meta.events.register("before-send.bedrock-runtime.ConverseStream", stream)
    elif mode == "timeout":
        def timeout(request: Any, **_: Any) -> None:
            raise ReadTimeoutError(endpoint_url=request.url)

        client.meta.events.register("before-send.bedrock-runtime", timeout)
    else:
        def failed(request: Any, **_: Any) -> AWSResponse:
            return AWSResponse(request.url, 400, {"x-amzn-ErrorType": "ValidationException:http://internal",
                                                  "content-type": "application/json"},
                               _Raw(b'{"message":"The model returned an error"}'))  # fmt: skip

        client.meta.events.register("before-send.bedrock-runtime", failed)
    return BedrockConverse(client, BEDROCK_MODEL)


@pytest.fixture(params=["ollama", "bedrock"])
def provider(request: pytest.FixtureRequest) -> Iterator[Factory]:
    if request.param == "bedrock":
        yield _bedrock
        return
    servers: list[HTTPServer] = []

    def make(mode: str) -> LLMProvider:
        handler = type("Handler", (_FakeOllama,), {"mode": mode})
        server = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return OllamaChat(f"http://127.0.0.1:{server.server_port}", OLLAMA_MODEL, timeout=0.5)

    yield make
    for server in servers:
        server.shutdown()


def test_complete_maps_messages_and_returns_text_and_usage(provider: Factory) -> None:
    completion = provider("complete").complete(MESSAGES, system=SYSTEM, max_tokens=MAX_TOKENS)
    assert completion == Completion("The account is locked.", input_tokens=21, output_tokens=4, stop_reason="end_turn")


def test_stream_yields_the_reply_in_order(provider: Factory) -> None:
    chunks = list(provider("stream").stream(MESSAGES, system=SYSTEM, max_tokens=MAX_TOKENS))
    assert chunks == REPLY


def _call(llm: LLMProvider, call: str) -> object:
    if call == "complete":
        return llm.complete(MESSAGES, system=SYSTEM, max_tokens=MAX_TOKENS)
    return list(llm.stream(MESSAGES, system=SYSTEM, max_tokens=MAX_TOKENS))


@pytest.mark.parametrize("call", ["complete", "stream"])
def test_timeout_is_reported_as_llm_timeout(provider: Factory, call: str) -> None:
    with pytest.raises(LLMTimeoutError):
        _call(provider("timeout"), call)


@pytest.mark.parametrize("call", ["complete", "stream"])
def test_other_failures_are_llm_errors_not_timeouts(provider: Factory, call: str) -> None:
    with pytest.raises(LLMError) as raised:
        _call(provider("error"), call)
    assert not isinstance(raised.value, LLMTimeoutError)
