"""Azure AI Document Intelligence: OCR + layout for scanned PDFs and images.

Why a dedicated document model in front of the LLM (instead of sending page images straight to a
multimodal LLM):
* It is a deterministic, versioned OCR/layout service with per-word confidence and bounding boxes, so an
  extracted value can be traced back to a region on the page (audit, reviewer highlighting).
* Its `prebuilt-layout` model returns Markdown with tables preserved, which is a compact, cheap input for
  the existing text extraction stage: the rest of the pipeline is unchanged.
* Prebuilt `receipt` / `invoice` models give a no-LLM baseline for the same fields.
Whether it is actually better than a vision LLM on real documents is measured, not assumed:
see `docflow.realdocs` and the report.

Requires `uv sync --extra realdocs` and AZURE_DOCINTEL_ENDPOINT (+ AZURE_DOCINTEL_KEY, or Entra ID).
"""

from __future__ import annotations

from typing import Any

from docflow.config import Settings, get_settings


def _client(cfg: Settings) -> Any:
    from azure.ai.documentintelligence.aio import DocumentIntelligenceClient

    if not cfg.azure_docintel_endpoint:
        raise RuntimeError("AZURE_DOCINTEL_ENDPOINT is not set; Document Intelligence is unavailable.")
    if cfg.azure_docintel_key:
        from azure.core.credentials import AzureKeyCredential

        cred: Any = AzureKeyCredential(cfg.azure_docintel_key)
    else:
        from azure.identity.aio import DefaultAzureCredential

        cred = DefaultAzureCredential()
    return DocumentIntelligenceClient(cfg.azure_docintel_endpoint, cred)


async def analyze(data: bytes, model_id: str = "prebuilt-layout", settings: Settings | None = None) -> Any:
    """Run a Document Intelligence model; layout results come back as Markdown in `result.content`."""
    cfg = settings or get_settings()
    kw: dict[str, Any] = {"output_content_format": "markdown"} if model_id == "prebuilt-layout" else {}
    async with _client(cfg) as client:
        poller = await client.begin_analyze_document(model_id, body=data, content_type="application/octet-stream",
                                                     **kw)
        return await poller.result()


async def to_markdown(data: bytes, settings: Settings | None = None) -> str:
    """Scanned PDF / image bytes -> Markdown text for the pipeline's extraction stage."""
    return (await analyze(data, "prebuilt-layout", settings)).content or ""


def receipt_fields(result: Any) -> dict[str, Any]:
    """Pull MerchantName / TransactionDate / Total from a `prebuilt-receipt` result (no LLM involved)."""
    docs = getattr(result, "documents", None) or []
    if not docs:
        return {"merchant_name": None, "receipt_date": None, "total": None, "currency": None}
    f = docs[0].fields or {}

    def val(name: str) -> Any:
        x = f.get(name)
        if x is None:
            return None
        for attr in ("value_string", "value_date", "value_number"):
            v = getattr(x, attr, None)
            if v is not None:
                return v
        cur = getattr(x, "value_currency", None)
        if cur is not None:
            return cur
        return getattr(x, "content", None)

    total = val("Total")
    currency = None
    if total is not None and hasattr(total, "amount"):
        currency = getattr(total, "currency_code", None)
        total = total.amount
    date = val("TransactionDate")
    return {"merchant_name": val("MerchantName"), "receipt_date": str(date) if date is not None else None,
            "total": float(total) if isinstance(total, int | float) else None, "currency": currency}
