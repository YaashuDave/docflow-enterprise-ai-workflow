"""Document ingestion: LangChain loaders for digital text/PDF; Azure Document Intelligence for scans and images."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from langchain_community.document_loaders import PyPDFLoader

SUPPORTED = {".txt", ".md", ".eml", ".pdf"}
IMAGES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}


def load_document(filename: str, data: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError(f"Unsupported file type {suffix}; supported: {sorted(SUPPORTED)}")
    if suffix == ".pdf":
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "upload.pdf"
            p.write_bytes(data)
            pages = PyPDFLoader(str(p)).load()
        text = "\n".join(page.page_content for page in pages)
    else:
        text = data.decode("utf-8", errors="replace")
    text = text.strip()
    if not text:
        raise ValueError("Document contains no extractable text (scanned PDFs need OCR, e.g. Azure Document "
                         "Intelligence, before this pipeline).")
    return text


async def load_document_async(filename: str, data: bytes, settings: Any = None) -> str:
    """Like `load_document`, plus OCR: images, and PDFs with no text layer, go through Azure AI Document
    Intelligence (prebuilt-layout -> Markdown) when it is configured. Digital PDFs keep the cheap local path."""
    from docflow.config import get_settings

    cfg = settings or get_settings()
    suffix = Path(filename).suffix.lower()
    if suffix in IMAGES or suffix == ".pdf":
        text = ""
        if suffix == ".pdf":
            try:
                text = load_document(filename, data)
            except ValueError:
                text = ""
        if text:
            return text
        if not cfg.azure_docintel_endpoint:
            raise ValueError("Scanned PDFs and images need OCR: set AZURE_DOCINTEL_ENDPOINT (Azure AI Document "
                             "Intelligence) to enable it.")
        from docflow.ingest.docintel import to_markdown

        md = (await to_markdown(data, cfg)).strip()
        if not md:
            raise ValueError("Document Intelligence found no text in the document.")
        return md
    return load_document(filename, data)
