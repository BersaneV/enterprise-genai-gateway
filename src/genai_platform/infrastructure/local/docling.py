"""Docling: PDF (layout, tables), Office files and audio (Whisper ASR). `make install-local`."""

from __future__ import annotations

import tempfile
from pathlib import Path

from docling.datamodel import asr_model_specs
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import AsrPipelineOptions
from docling.document_converter import AudioFormatOption, DocumentConverter
from docling.pipeline.asr_pipeline import AsrPipeline

from genai_platform.domain.documents import SourceDocument


class DoclingConverter:
    def __init__(self) -> None:
        asr = AsrPipelineOptions(asr_options=asr_model_specs.WHISPER_TINY)
        self._converter = DocumentConverter(
            format_options={
                InputFormat.AUDIO: AudioFormatOption(pipeline_cls=AsrPipeline, pipeline_options=asr)
            }
        )

    def convert(self, doc: SourceDocument) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / Path(doc.uri).name
            path.write_bytes(doc.data)
            return str(self._converter.convert(path).document.export_to_markdown())
