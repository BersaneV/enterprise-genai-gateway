"""Oracle (4) EntityExtractor: regex rules and Comprehend return entities found in the text."""

from __future__ import annotations

from collections.abc import Iterator

import boto3
import pytest
from botocore.stub import Stubber

from genai_platform.application.ports import EntityExtractor
from genai_platform.infrastructure.aws.comprehend import ComprehendEntityExtractor
from genai_platform.infrastructure.local.entities import RegexEntityExtractor

TEXT = "Ask marisol.quenby@larkspur.example to review AC-2 before 2026-01-15."


@pytest.fixture(params=["regex", "comprehend"])
def extractor(request: pytest.FixtureRequest) -> Iterator[EntityExtractor]:
    if request.param == "regex":
        yield RegexEntityExtractor()
        return
    client = boto3.client("comprehend", region_name="us-east-1", aws_access_key_id="x",
                          aws_secret_access_key="x")  # fmt: skip
    start = TEXT.index("2026")
    with Stubber(client) as stub:
        stub.add_response(
            "detect_entities",
            {"Entities": [{"Type": "DATE", "Text": "2026-01-15", "Score": 0.99,
                           "BeginOffset": start, "EndOffset": start + 10}]},
            {"Text": TEXT, "LanguageCode": "en"},
        )  # fmt: skip
        yield ComprehendEntityExtractor(client)


def test_entities_come_from_the_text(extractor: EntityExtractor) -> None:
    entities = extractor.extract(TEXT)
    assert all(e.text in TEXT for e in entities)
    assert any(e.kind == "DATE" and e.text == "2026-01-15" for e in entities)
