"""Ollama HTTP client (stdlib only) and the qwen3-vl image transcriber."""

from __future__ import annotations

import base64
import json
import urllib.request
from typing import Any

VISION_PROMPT = (
    "Transcribe all the text in this image as Markdown, keeping lists and tables. "
    "Do not add commentary."
)


def post(base_url: str, path: str, body: dict[str, Any], timeout: float = 300) -> Any:
    if not base_url.startswith(("http://", "https://")):
        raise ValueError(f"Ollama URL must be http(s): {base_url!r}")
    request = urllib.request.Request(  # noqa: S310 - scheme checked above
        base_url.rstrip("/") + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - scheme checked  # noqa: S310
        return json.load(response)


class OllamaVision:
    def __init__(self, base_url: str, model: str = "qwen3-vl:4b") -> None:
        self._url, self._model = base_url, model

    def __call__(self, image: bytes) -> str:
        message = {
            "role": "user",
            "content": VISION_PROMPT,
            "images": [base64.b64encode(image).decode()],
        }
        body = {
            "model": self._model,
            "messages": [message],
            "stream": False,
            "think": False,
            "options": {"temperature": 0},
        }
        return str(post(self._url, "/api/chat", body)["message"]["content"])
