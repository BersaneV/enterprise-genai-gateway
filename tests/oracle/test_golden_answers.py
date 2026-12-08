"""Oracle (1): 20 golden questions; the expected passage is cited in 100% of them.

The LLM is a deterministic double, so a correct citation can only come from retrieval
(hybrid search + RRF + rerank), never from the model's text.
"""

from __future__ import annotations

import json
from functools import partial
from pathlib import Path

import pytest
from doubles_rag import OverlapReranker, ScriptedLLM

from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.rag import AnswerQuestion
from genai_platform.domain.answers import NO_EVIDENCE
from genai_platform.domain.chunking import hierarchical_chunks
from genai_platform.infrastructure.local.embedders import HashingEmbedder
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.filesystem import FilesystemDocumentStore
from genai_platform.infrastructure.local.memory import (
    InMemoryConversationStore,
    InMemoryVectorIndex,
)
from genai_platform.infrastructure.local.parsers import LocalParser
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.infrastructure.local.wiki import WikiConnector

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "data" / "corpus"
GOLDEN = json.loads((ROOT / "evals" / "golden" / "slice-02.json").read_text(encoding="utf-8"))
TEXT_FORMATS = {".md", ".html", ".csv"}
COLLECTION = "golden-answers"
OUT_OF_CORPUS = ["Who won the 1998 football world cup final?", "Who painted the Mona Lisa?"]

embedder = HashingEmbedder()
index = InMemoryVectorIndex()


def _answers(llm: ScriptedLLM) -> AnswerQuestion:
    return AnswerQuestion(
        llm=llm,
        embedder=embedder,
        index=index,
        reranker=OverlapReranker(),
        prompts=YamlPromptRegistry(ROOT / "prompts"),
        conversations=InMemoryConversationStore(),
        collection=COLLECTION,
    )


@pytest.fixture(scope="module", autouse=True)
def _ingest_corpus() -> None:
    ingest = IngestDocument(
        parser=LocalParser(),
        extractor=RegexEntityExtractor(),
        embedder=embedder,
        index=index,
        chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400),
        collection=COLLECTION,
    )
    stores = [FilesystemDocumentStore(CORPUS / "files", name="files"), WikiConnector(CORPUS / "wiki")]
    for store in stores:
        for uri in store.list_uris():
            if Path(uri).suffix in TEXT_FORMATS:
                ingest.execute(store.get(uri))


def test_golden_set_has_20_questions() -> None:
    assert len(GOLDEN) == 20
    assert len({c["query"] for c in GOLDEN}) == 20


@pytest.mark.parametrize("case", GOLDEN, ids=[c["uri"] + ":" + c["expected"][:20] for c in GOLDEN])
def test_answer_cites_the_expected_passage(case: dict[str, str]) -> None:
    answer = _answers(ScriptedLLM()).execute(case["query"])
    assert answer.grounded
    assert 0.0 < answer.confidence <= 1.0
    assert [c.number for c in answer.citations] == list(range(1, len(answer.citations) + 1))
    assert any(c.doc_id == case["uri"] and case["expected"] in c.text for c in answer.citations), [
        (c.doc_id, c.text[:60]) for c in answer.citations
    ]


@pytest.mark.parametrize("case", GOLDEN[:5], ids=[c["uri"] for c in GOLDEN[:5]])
def test_citations_ignore_what_the_model_claims(case: dict[str, str]) -> None:
    liar = ScriptedLLM("Per wiki/FAKE-1.md [7] and [42], the answer is yes.")
    answer = _answers(liar).execute(case["query"])
    assert answer.citations, "citations come from retrieval even when the model cites nonsense"
    assert all(c.doc_id != "wiki/FAKE-1.md" for c in answer.citations)
    assert any(c.doc_id == case["uri"] and case["expected"] in c.text for c in answer.citations)


@pytest.mark.parametrize("question", OUT_OF_CORPUS)
def test_question_outside_the_corpus_has_no_evidence(question: str) -> None:
    llm = ScriptedLLM()
    answer = _answers(llm).execute(question)
    assert not answer.grounded
    assert answer.text == NO_EVIDENCE
    assert answer.citations == ()
