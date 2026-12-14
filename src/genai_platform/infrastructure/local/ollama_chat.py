"""LLMProvider on Ollama /api/chat (qwen3.5:4b by default): sync and NDJSON streaming, stdlib."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager
from http.client import HTTPResponse
from typing import Any

from genai_platform.application.ports import Completion, LLMError, LLMTimeoutError
from genai_platform.domain.answers import Message


class OllamaChat:
    def __init__(self, base_url: str, model: str = "qwen3.5:4b", timeout: float = 120) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError(f"Ollama URL must be http(s): {base_url!r}")
        self._url, self.model, self._timeout = base_url.rstrip("/"), model, timeout

    def _body(
        self,
        messages: Sequence[Message],
        system: str,
        max_tokens: int,
        temperature: float,
        stream: bool,
    ) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": [{"role": "system", "content": system}]
            + [{"role": m.role, "content": m.content} for m in messages],
            "stream": stream,
            "think": False,  # qwen3.5 reasons by default; the answer must be fast and plain
            "options": {"num_predict": max_tokens, "temperature": temperature},
        }

    @contextmanager
    def _post(self, body: dict[str, Any]) -> Iterator[HTTPResponse]:
        request = urllib.request.Request(  # noqa: S310 - scheme checked in __init__
            self._url + "/api/chat",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                yield response
        except TimeoutError as error:
            raise LLMTimeoutError(f"{self.model}: no answer in {self._timeout}s") from error
        except urllib.error.HTTPError as error:
            raise LLMError(f"{self.model}: HTTP {error.code} {error.read()[:200]!r}") from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError | socket.timeout):
                raise LLMTimeoutError(f"{self.model}: no answer in {self._timeout}s") from error
            raise LLMError(f"{self.model}: {error.reason}") from error

    def complete(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Completion:
        with self._post(self._body(messages, system, max_tokens, temperature, False)) as response:
            data = json.load(response)
        return Completion(
            text=str(data["message"]["content"]),
            input_tokens=int(data.get("prompt_eval_count", 0)),
            output_tokens=int(data.get("eval_count", 0)),
            stop_reason={"stop": "end_turn", "length": "max_tokens"}.get(
                str(data.get("done_reason")), str(data.get("done_reason"))
            ),
        )

    def stream(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Generator[str, None, str | None]:
        with self._post(self._body(messages, system, max_tokens, temperature, True)) as response:
            for line in response:
                if not line.strip():
                    continue
                data = json.loads(line)
                if "error" in data:
                    raise LLMError(f"{self.model}: {data['error']}")
                if text := data.get("message", {}).get("content", ""):
                    yield str(text)
                if data.get("done"):
                    return "max_tokens" if data.get("done_reason") == "length" else None
        return None
