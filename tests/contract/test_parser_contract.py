"""Oracle (4) Parser: the local parser and Textract both turn documents into searchable text."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber

from genai_platform.application.ports import Parser
from genai_platform.domain.documents import DocumentMetadata, SourceDocument, UnsupportedFormatError
from genai_platform.infrastructure.aws.textract import TextractParser
from genai_platform.infrastructure.local.parsers import LocalParser

META = DocumentMetadata(author="a", domain="d", version="1")
CORPUS = Path(__file__).resolve().parents[2] / "data" / "corpus" / "files" / "policies"


def _doc(name: str, data: bytes) -> SourceDocument:
    return SourceDocument(uri=f"files/{name}", data=data, metadata=META)


LOCAL_CASES = [
    ("note.md", b"# Title\n\nPasswords rotate yearly.\n", "Passwords rotate yearly."),
    ("page.html", b"<html><body><h1>Rules</h1><p>No <b>USB</b> drives.</p></body></html>", "No USB drives."),
    ("table.csv", b"record,period\nResumes,18 months\n", "18 months"),
    ("image.png", b"\x89PNG fake", "Minimum length 14"),
]


def _textract_response(text: str) -> dict[str, object]:
    return {"Blocks": [{"BlockType": "LINE", "Id": "1", "Text": text}]}


@pytest.fixture(params=["local", "aws"])
def parser_cases(request: pytest.FixtureRequest) -> Iterator[tuple[Parser, list[tuple[str, bytes, str]]]]:
    if request.param == "local":
        yield LocalParser(vision=lambda image: "Minimum length 14"), LOCAL_CASES
        return
    client = boto3.client("textract", region_name="us-east-1", aws_access_key_id="x",
                          aws_secret_access_key="x")  # fmt: skip
    cases = [("scan.png", b"\x89PNG fake", "Report phishing"), ("form.pdf", b"%PDF-1.7", "Owner: CISO")]
    with Stubber(client) as stub:
        for _, data, text in cases:
            stub.add_response(
                "analyze_document",
                _textract_response(text),
                {"Document": {"Bytes": data}, "FeatureTypes": ["TABLES"]},
            )
        yield TextractParser(client), cases


def test_parse_extracts_the_text(parser_cases: tuple[Parser, list[tuple[str, bytes, str]]]) -> None:
    parser, cases = parser_cases
    for name, data, expected in cases:
        assert expected in parser.parse(_doc(name, data)), name


@pytest.mark.parametrize("parser", [LocalParser(), TextractParser(boto3.client(
    "textract", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x"))])  # fmt: skip
def test_unsupported_format_is_rejected(parser: Parser) -> None:
    with pytest.raises(UnsupportedFormatError):
        parser.parse(_doc("archive.xyz", b"???"))


def test_binary_formats_need_a_converter() -> None:
    with pytest.raises(UnsupportedFormatError):
        LocalParser().parse(_doc("scan.png", b"\x89PNG"))


def test_docling_extracts_the_pdf_table() -> None:
    pytest.importorskip("docling")
    from genai_platform.infrastructure.local.docling import DoclingConverter

    data = (CORPUS / "access-review-standard.pdf").read_bytes()
    text = LocalParser(converter=DoclingConverter()).parse(_doc("access-review-standard.pdf", data))
    assert "Privileged administrator" in text
    assert "|" in text, "the review table must come out as a table"
