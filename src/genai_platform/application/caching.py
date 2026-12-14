"""AnswerCaching: exact by hash of the question, then semantic by embedding similarity, always
inside one scope (permission boundary, corpus, catalog, prompts, policies). The cache is an
optimisation: a store or embedder that fails means a model call, never a failed request."""

from __future__ import annotations

import logging
from dataclasses import replace

from genai_platform.application.ports import AnswerCache, Embedder
from genai_platform.domain.answers import CacheHit
from genai_platform.domain.cache import CachedAnswer, guard_terms, question_key

log = logging.getLogger(__name__)


class AnswerCaching:
    def __init__(
        self,
        store: AnswerCache,
        *,
        embedder: Embedder,
        threshold: float | None,
        namespace: str = "",
    ) -> None:
        if threshold is not None and not 0 < threshold <= 1:
            raise ValueError("the semantic threshold is a cosine similarity in (0, 1]")
        self._store, self._embedder, self._threshold = store, embedder, threshold
        self._namespace = namespace

    def lookup(self, scope: str, question: str) -> tuple[CachedAnswer, CacheHit] | None:
        scope = self._namespace + scope
        try:
            if entry := self._store.get(scope, question_key(question)):
                return entry, CacheHit("exact", 1.0, entry.model)
            if self._threshold is None:
                return None
            found = self._store.nearest(scope, self._embedder.embed([question])[0])
        except Exception:
            log.warning("answer cache lookup failed; asking the model", exc_info=True)
            return None
        if found is None:
            return None
        entry, similarity = found
        # `not >=`: a NaN similarity (a zero vector) is a miss.
        if not similarity >= self._threshold or entry.terms != guard_terms(question):
            return None
        return entry, CacheHit("semantic", similarity, entry.model)

    def save(self, scope: str, question: str, entry: CachedAnswer) -> None:
        try:
            vector = None if self._threshold is None else self._embedder.embed([question])[0]
            self._store.put(
                self._namespace + scope,
                question_key(question),
                vector,
                replace(entry, terms=guard_terms(question)),
            )
        except Exception:
            log.warning("answer cache write failed", exc_info=True)
