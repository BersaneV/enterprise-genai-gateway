"""Reranker on a fastembed cross-encoder (ONNX, no torch): ms-marco-MiniLM-L-6-v2 by default.

The model's logits go through a sigmoid so scores are relevance in [0, 1], like Bedrock Rerank.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property

from fastembed.rerank.cross_encoder import TextCrossEncoder

from genai_platform.domain.answers import sigmoid


class FastembedReranker:
    def __init__(
        self, model: str = "Xenova/ms-marco-MiniLM-L-6-v2", cache_dir: str | None = None
    ) -> None:
        self._name, self._cache = model, cache_dir

    @cached_property
    def _model(self) -> TextCrossEncoder:  # downloaded (~90 MB) and loaded on first use
        return TextCrossEncoder(model_name=self._name, cache_dir=self._cache)

    def rerank(self, query: str, passages: Sequence[str], top_k: int) -> list[tuple[int, float]]:
        if not passages:
            return []
        scores = [sigmoid(float(s)) for s in self._model.rerank(query, list(passages))]
        ranked = sorted(enumerate(scores), key=lambda pair: -pair[1])
        return ranked[:top_k]
