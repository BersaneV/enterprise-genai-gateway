"""Reranker contract: fastembed cross-encoder (real ONNX model) and Bedrock Rerank (Stubber) return
(index, relevance in [0, 1]) best first, at most top_k, and put the relevant passage on top."""

from __future__ import annotations

from collections.abc import Iterator

import boto3
import pytest
from botocore.stub import Stubber

from genai_platform.application.ports import Reranker
from genai_platform.infrastructure.aws.bedrock import BedrockReranker
from genai_platform.infrastructure.local.rerankers import FastembedReranker

QUERY = "Who do we notify within one hour of a SEV-1 customer data breach?"
PASSAGES = [
    "Backup snapshots are kept for 35 days in the backup vault.",
    "SEV-1: confirmed breach of customer data. Page the incident commander and notify the"
    " privacy office within one hour.",
    "Mining cryptocurrency on company hardware or cloud accounts is prohibited.",
]
MODEL_ARN = "arn:aws:bedrock:us-west-2::foundation-model/cohere.rerank-v3-5:0"


@pytest.fixture(params=["fastembed", "bedrock"])
def reranker(request: pytest.FixtureRequest) -> Iterator[Reranker]:
    if request.param == "fastembed":
        yield FastembedReranker()
        return
    client = boto3.client("bedrock-agent-runtime", region_name="us-west-2",
                          aws_access_key_id="x", aws_secret_access_key="x")  # fmt: skip
    with Stubber(client) as stub:
        stub.add_response(
            "rerank",
            {
                "results": [
                    {"index": 1, "relevanceScore": 0.91},
                    {"index": 2, "relevanceScore": 0.02},
                ]
            },
            {
                "queries": [{"type": "TEXT", "textQuery": {"text": QUERY}}],
                "sources": [
                    {
                        "type": "INLINE",
                        "inlineDocumentSource": {"type": "TEXT", "textDocument": {"text": p}},
                    }
                    for p in PASSAGES
                ],
                "rerankingConfiguration": {
                    "type": "BEDROCK_RERANKING_MODEL",
                    "bedrockRerankingConfiguration": {
                        "numberOfResults": 2,
                        "modelConfiguration": {"modelArn": MODEL_ARN},
                    },
                },
            },
        )
        yield BedrockReranker(client, MODEL_ARN)


def test_relevant_passage_first_scores_in_unit_range(reranker: Reranker) -> None:
    ranked = reranker.rerank(QUERY, PASSAGES, top_k=2)
    assert len(ranked) == 2
    assert ranked[0][0] == 1
    assert len({i for i, _ in ranked}) == 2 and all(0 <= i < len(PASSAGES) for i, _ in ranked)
    assert all(0.0 <= s <= 1.0 for _, s in ranked)
    assert ranked[0][1] >= ranked[1][1]
    assert ranked[0][1] > 0.5 > ranked[1][1]


def test_no_passages_no_call(reranker: Reranker) -> None:
    assert reranker.rerank(QUERY, [], top_k=3) == []
