"""Oracle (4) Embedder: hashing, Ollama and Titan V2 all return 1024-dim unit vectors per text."""

from __future__ import annotations

import io
import json
import math
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from genai_platform.application.ports import Embedder
from genai_platform.infrastructure.aws.titan import TitanEmbedder
from genai_platform.infrastructure.local.embedders import HashingEmbedder, OllamaEmbedder

TEXTS = ["least privilege", "audit record retention", "least privilege"]
DIMS = 1024


def _unit(seed: int) -> list[float]:
    vector = [float((seed * 31 + i) % 7) for i in range(DIMS)]
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector]


class _FakeOllama(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/api/embed" and body["model"] == "qwen3-embedding:0.6b"
        payload = json.dumps({"embeddings": [_unit(len(t)) for t in body["input"]]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


@pytest.fixture(params=["hashing", "ollama", "titan"])
def embedder(request: pytest.FixtureRequest) -> Iterator[Embedder]:
    if request.param == "hashing":
        yield HashingEmbedder()
    elif request.param == "ollama":
        server = HTTPServer(("127.0.0.1", 0), _FakeOllama)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield OllamaEmbedder(f"http://127.0.0.1:{server.server_port}", "qwen3-embedding:0.6b")
        server.shutdown()
    else:
        client = boto3.client("bedrock-runtime", region_name="us-east-1", aws_access_key_id="x",
                              aws_secret_access_key="x")  # fmt: skip
        with Stubber(client) as stub:
            for text in TEXTS:
                body = json.dumps({"embedding": _unit(len(text))}).encode()
                stub.add_response(
                    "invoke_model",
                    {"body": StreamingBody(io.BytesIO(body), len(body)), "contentType": "application/json"},
                    {"modelId": "amazon.titan-embed-text-v2:0", "body": ANY,
                     "contentType": "application/json", "accept": "application/json"},
                )  # fmt: skip
            yield TitanEmbedder(client)


def test_one_unit_vector_per_text(embedder: Embedder) -> None:
    vectors = embedder.embed(TEXTS)
    assert embedder.dimensions == DIMS
    assert len(vectors) == len(TEXTS)
    for vector in vectors:
        assert len(vector) == DIMS
        assert math.isclose(math.sqrt(sum(v * v for v in vector)), 1.0, rel_tol=1e-3)
    assert vectors[0] == vectors[2], "same text, same vector"


def test_empty_batch_returns_nothing(embedder: Embedder) -> None:
    assert embedder.embed([]) == []
