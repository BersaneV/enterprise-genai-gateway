"""Embedder on Amazon Titan Text Embeddings V2: 1024 normalized dims, like qwen3-embedding."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

MODEL_ID = "amazon.titan-embed-text-v2:0"


class TitanEmbedder:
    dimensions = 1024

    def __init__(self, client: Any, model_id: str = MODEL_ID) -> None:
        self._bedrock, self._model_id = client, model_id

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        # One text per call; CreateModelInvocationJob (batch inference) suits bulk backfills.
        vectors = []
        for text in texts:
            body = json.dumps({"inputText": text, "dimensions": self.dimensions, "normalize": True})
            response = self._bedrock.invoke_model(
                modelId=self._model_id,
                body=body,
                contentType="application/json",
                accept="application/json",
            )
            vectors.append([float(v) for v in json.loads(response["body"].read())["embedding"]])
        return vectors
