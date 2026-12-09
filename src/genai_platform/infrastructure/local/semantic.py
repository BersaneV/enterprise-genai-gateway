"""Semantic matching for the guardrails: a multilingual sentence embedder (fastembed, ONNX) and
nearest-prototype scoring. Topics, jailbreaks and text addressed to the model are described by
examples in the policy; a text matches when it is close to an offensive example and closer to it
than to the defensive ("benign") ones, in any of the languages the embedder covers."""

from __future__ import annotations

import os
import threading
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from fastembed import TextEmbedding

CACHE = (
    Path(os.environ.get("GUARDRAIL_CACHE", Path.home() / ".cache" / "genai-gateway")) / "fastembed"
)


class Embedder:
    """fastembed model behind a lock (its tokenizer is not documented as thread-safe)."""

    def __init__(self, model: str) -> None:
        self._model = TextEmbedding(model, cache_dir=str(CACHE))
        self._lock = threading.Lock()

    def unit(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 1), dtype=np.float32)
        with self._lock:
            vectors = np.array(list(self._model.embed(list(texts))), dtype=np.float32)
        unit: np.ndarray = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
        return unit


class Prototypes:
    """Offensive and defensive examples of one idea; `score` is how much a text matches it."""

    def __init__(
        self, embedder: Embedder, positive: Sequence[str], negative: Sequence[str] = ()
    ) -> None:
        self._embedder = embedder
        self._pos, self._neg = embedder.unit(positive), embedder.unit(negative)

    def scores(self, vectors: np.ndarray) -> list[tuple[float, float]]:
        """(nearest offensive similarity, nearest defensive similarity) for each vector."""
        pos = (vectors @ self._pos.T).max(axis=1)
        neg = (vectors @ self._neg.T).max(axis=1) if len(self._neg) else np.full(len(vectors), -1.0)
        return [(float(p), float(n)) for p, n in zip(pos, neg, strict=True)]
