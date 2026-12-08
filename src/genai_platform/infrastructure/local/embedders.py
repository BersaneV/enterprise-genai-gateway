"""Embedders: Ollama (qwen3-embedding, 1024 dims) and a deterministic hashing embedder for CI."""

from __future__ import annotations

import itertools
import math
import re
import zlib
from collections import Counter
from collections.abc import Sequence

from genai_platform.infrastructure.local.ollama import post

STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "for",
        "from",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "our",
        "that",
        "the",
        "their",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "which",
        "who",
        "with",
    ]
)


def _unit(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


class HashingEmbedder:
    """Words and word pairs hashed into a fixed space (signed feature hashing, sublinear counts).

    Lexical rather than semantic, but deterministic: CI uses it instead of a model.
    """

    def __init__(self, dimensions: int = 1024) -> None:
        self.dimensions = dimensions

    def _vector(self, text: str) -> list[float]:
        words = [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOPWORDS]
        features = Counter([*words, *(f"{a} {b}" for a, b in itertools.pairwise(words))])
        vector = [0.0] * self.dimensions
        for feature, count in (features or Counter([text])).items():
            h = zlib.crc32(feature.encode())
            vector[h % self.dimensions] += (1 + math.log(count)) * (1 if h & 1 << 31 else -1)
        return _unit(vector)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]


class OllamaEmbedder:
    def __init__(
        self,
        base_url: str,
        model: str = "qwen3-embedding:0.6b",
        batch_size: int = 32,
        dimensions: int = 1024,
    ) -> None:
        self._url, self._model, self._batch = base_url, model, batch_size
        self.dimensions = dimensions

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch):
            batch = list(texts[start : start + self._batch])
            out = post(self._url, "/api/embed", {"model": self._model, "input": batch})[
                "embeddings"
            ]
            if len(out) != len(batch) or any(len(v) != self.dimensions for v in out):
                raise ValueError(f"{self._model} returned unexpected embedding shapes")
            vectors += [_unit([float(x) for x in v]) for v in out]
        return vectors
