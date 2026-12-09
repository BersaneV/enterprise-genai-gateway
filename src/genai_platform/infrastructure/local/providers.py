"""ProviderRegistry for local models: one OllamaChat per catalog model, created on first use."""

from __future__ import annotations

import threading

from genai_platform.application.ports import LLMProvider
from genai_platform.infrastructure.local.ollama_chat import OllamaChat


class OllamaProviders:
    def __init__(self, base_url: str, *, timeout: float = 120) -> None:
        self._url, self._timeout = base_url, timeout
        self._chats: dict[str, OllamaChat] = {}
        self._lock = threading.Lock()

    def provider(self, model: str) -> LLMProvider:
        with self._lock:
            if model not in self._chats:
                self._chats[model] = OllamaChat(self._url, model, timeout=self._timeout)
            return self._chats[model]
