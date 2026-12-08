"""Oracle (1): properties every chunker must hold for any input text."""

from __future__ import annotations

import string
from collections.abc import Sequence
from typing import Protocol

from hypothesis import given, settings
from hypothesis import strategies as st

from genai_platform.domain.chunking import fixed_chunks, hierarchical_chunks, semantic_chunks


class Span(Protocol):
    start: int
    end: int
    text: str
    parent: int | None


_words = st.text(alphabet=string.ascii_letters + "0123456789áçé-", min_size=1, max_size=40)
_seps = st.sampled_from([" ", "  ", "\n", "\n\n", ". ", "! ", "? ", ".\n\n", "\t", "\n\n\n", ";"])
TEXTS = st.one_of(
    st.lists(st.tuples(_words, _seps), max_size=300).map(lambda p: "".join(w + s for w, s in p)),
    st.text(max_size=600),
)


def _assert_lossless(text: str, spans: Sequence[Span], max_len: int) -> None:
    covered: set[int] = set()
    for span in spans:
        assert text[span.start : span.end] == span.text
        assert 0 < len(span.text) <= max_len
        assert span.text.strip(), "whitespace-only chunk"
        covered.update(range(span.start, span.end))
    lost = [i for i, ch in enumerate(text) if not ch.isspace() and i not in covered]
    assert lost == [], f"text lost at offsets {lost[:5]}"


@settings(max_examples=150, deadline=None)
@given(text=TEXTS, size=st.integers(1, 400), data=st.data())
def test_fixed_chunks_lose_nothing_and_respect_size(text: str, size: int, data: st.DataObject) -> None:
    overlap = data.draw(st.integers(0, size - 1))
    spans = fixed_chunks(text, size=size, overlap=overlap)
    _assert_lossless(text, spans, size)
    starts = [s.start for s in spans]
    assert starts == sorted(set(starts)), "fixed chunks must advance"
    assert all(s.parent is None for s in spans)


@settings(max_examples=150, deadline=None)
@given(text=TEXTS, max_chars=st.integers(1, 400))
def test_semantic_chunks_lose_nothing_respect_size_and_keep_order(text: str, max_chars: int) -> None:
    spans = semantic_chunks(text, max_chars=max_chars)
    _assert_lossless(text, spans, max_chars)
    assert all(a.end <= b.start for a, b in zip(spans, spans[1:], strict=False))
    assert all(s.parent is None for s in spans)


@settings(max_examples=150, deadline=None)
@given(text=TEXTS, parent_size=st.integers(2, 800), data=st.data())
def test_hierarchical_chunks_have_consistent_parents_and_children(
    text: str, parent_size: int, data: st.DataObject
) -> None:
    child_size = data.draw(st.integers(1, parent_size))
    spans = hierarchical_chunks(text, parent_size=parent_size, child_size=child_size)
    parents = [s for s in spans if s.parent is None]
    children = [s for s in spans if s.parent is not None]
    _assert_lossless(text, parents, parent_size)
    _assert_lossless(text, children, child_size)
    for child in children:
        assert child.parent is not None
        parent = spans[child.parent]
        assert parent.parent is None, "only two levels"
        assert parent.start <= child.start and child.end <= parent.end
    for index, parent in enumerate(spans):
        if parent.parent is not None:
            continue
        own = [c for c in children if c.parent == index]
        assert own, "every parent has at least one child"
        _assert_lossless(parent.text, [_shift(c, parent.start) for c in own], child_size)


class _Shifted:
    def __init__(self, span: Span, offset: int) -> None:
        self.start, self.end = span.start - offset, span.end - offset
        self.text, self.parent = span.text, None


def _shift(span: Span, offset: int) -> Span:
    return _Shifted(span, offset)


def test_empty_text_has_no_chunks() -> None:
    assert fixed_chunks("", size=10, overlap=0) == []
    assert semantic_chunks("  \n ", max_chars=10) == []
    assert hierarchical_chunks("", parent_size=10, child_size=5) == []
