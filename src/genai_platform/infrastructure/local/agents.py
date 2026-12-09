"""Local pieces of the Strands runtime: models served by Ollama and sessions kept in files."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from strands.models.model import Model
from strands.models.ollama import OllamaModel
from strands.session.file_session_manager import FileSessionManager
from strands.session.session_manager import SessionManager

DEFAULT_ROLE = "default"


def ollama_models(
    host: str, models: str | Mapping[str, str], *, max_tokens: int = 2048, timeout: float = 180.0
) -> Callable[[str], Model]:
    """`role -> Model`. `models` is one model id, or role -> id with an optional `default`."""
    by_role = {DEFAULT_ROLE: models} if isinstance(models, str) else dict(models)

    def factory(role: str) -> Model:
        return OllamaModel(
            host,
            model_id=by_role.get(role) or by_role[DEFAULT_ROLE],
            temperature=0.0,
            max_tokens=max_tokens,
            additional_args={
                "think": False
            },  # reasoning models answer plainly; tool calls stay fast
            ollama_client_args={"timeout": timeout},
        )

    return factory


def file_sessions(storage_dir: Path) -> Callable[[str], SessionManager]:
    """`session id -> SessionManager` persisting the conversation as files under `storage_dir`."""
    return lambda session_id: FileSessionManager(
        session_id=session_id, storage_dir=str(storage_dir)
    )
