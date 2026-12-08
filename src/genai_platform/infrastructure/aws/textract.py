"""Parser on Amazon Textract AnalyzeDocument: lines plus tables rendered as Markdown."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from genai_platform.domain.documents import SourceDocument, UnsupportedFormatError

# shortcut: synchronous AnalyzeDocument reads images and single-page PDFs only; multi-page PDFs
# need StartDocumentAnalysis on an S3 object (or Bedrock Data Automation) when they show up.
SUPPORTED = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}


def _table_markdown(table: dict[str, Any], blocks: dict[str, dict[str, Any]]) -> str:
    cells: dict[tuple[int, int], str] = {}
    for rel in table.get("Relationships", []):
        for cell_id in rel["Ids"] if rel["Type"] == "CHILD" else []:
            cell = blocks[cell_id]
            words = [
                blocks[w].get("Text", "") for r in cell.get("Relationships", []) for w in r["Ids"]
            ]
            cells[(cell["RowIndex"], cell["ColumnIndex"])] = " ".join(words)
    if not cells:
        return ""
    rows, cols = max(r for r, _ in cells), max(c for _, c in cells)
    lines = [
        "| " + " | ".join(cells.get((r, c), "") for c in range(1, cols + 1)) + " |"
        for r in range(1, rows + 1)
    ]
    return "\n".join([lines[0], "|" + "---|" * cols, *lines[1:]])


class TextractParser:
    def __init__(self, client: Any) -> None:
        self._textract = client

    def parse(self, doc: SourceDocument) -> str:
        if Path(doc.uri).suffix.lower() not in SUPPORTED:
            raise UnsupportedFormatError(f"{doc.uri}: Textract reads PDF and images only")
        result = self._textract.analyze_document(
            Document={"Bytes": doc.data}, FeatureTypes=["TABLES"]
        )
        blocks = {b["Id"]: b for b in result["Blocks"]}
        lines = [b["Text"] for b in result["Blocks"] if b["BlockType"] == "LINE"]
        tables = [_table_markdown(b, blocks) for b in result["Blocks"] if b["BlockType"] == "TABLE"]
        return "\n\n".join(["\n".join(lines), *tables])
