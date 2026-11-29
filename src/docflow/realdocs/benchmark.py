"""Real scanned receipts -> structured fields, compared across ingestion strategies.

Why this exists: the 200-workflow suite is synthetic, clean text. Real enterprise input is photos and
scans. This track measures the extraction stage on two public, human-labelled receipt datasets:

* SROIE (ICDAR 2019, test split, 361 receipts, Malaysia): company, date, total.
* CORD v2 (test split, 100 receipts, Indonesia): total (rupiah with "." thousands separators, a real
  money-parsing trap: "60.000" is sixty thousand).

Pipelines (every one ends in the same strict-JSON-schema field set):
  vision      GPT image input -> fields                         (one multimodal call)
  ocr-text    dataset's own human-verified OCR words -> LLM      (upper bound: isolates OCR errors)
  di-layout   Document Intelligence prebuilt-layout Markdown -> LLM   (production ingest path)
  di-receipt  Document Intelligence prebuilt-receipt fields, no LLM   (specialised-model baseline)

Scoring (normalised exact match, like the SROIE key-information task):
  company: upper-case, alphanumerics only;  date: calendar date (gold parsed day-first);
  total: |pred - gold| <= 0.01.
Datasets are downloaded into datasets/external/ (git-ignored); see docs/REPORT.md for sources/licences.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from docflow.config import PROJECT_ROOT, RUNS_DIR, Settings, get_settings
from docflow.llm.factory import PRICING
from docflow.llm.schema import strict_schema

EXTERNAL = PROJECT_ROOT / "datasets" / "external"
PIPELINES = ("vision", "ocr-text", "di-layout", "di-receipt")


class ReceiptFields(BaseModel):
    merchant_name: str | None = Field(None, description="Name of the selling business exactly as printed "
                                                        "(the company name, not the address or branch)")
    receipt_date: str | None = Field(None, description="Transaction date as YYYY-MM-DD")
    total: float | None = Field(None, description="Final amount paid (after tax, discounts and rounding), as a "
                                                  "plain number")
    currency: str | None = Field(None, description="ISO 4217 code if it can be determined, else null")


SYSTEM = """You extract fields from a retail receipt for an expense-processing system.
Return only what the receipt shows; use null when a field is not present.
Money: interpret thousands separators by local convention (e.g. Indonesian "60.000" means 60000); output plain
numbers. The total is the final amount the customer paid, not a subtotal, tax line, cash tendered or change.
Dates: output YYYY-MM-DD; receipts from Malaysia/Indonesia write dates day-first."""


# --------------------------------------------------------------------------- datasets


@dataclass
class Sample:
    id: str
    image: bytes
    ocr_text: str
    gold: dict[str, Any]


def _read_parquet(path: Path) -> list[dict[str, Any]]:
    import pyarrow.parquet as pq

    if not path.exists():
        raise FileNotFoundError(f"{path} missing - download it first (see docs/REPORT.md, real-document track)")
    return pq.read_table(path).to_pylist()


def load_sroie() -> list[Sample]:
    out = []
    for r in _read_parquet(EXTERNAL / "sroie" / "test.parquet"):
        e = r["entities"] or {}
        out.append(Sample(id=r["key"], image=r["image"]["bytes"], ocr_text="\n".join(r["words"] or []),
                          gold={"merchant_name": e.get("company"), "receipt_date": e.get("date"),
                                "total": e.get("total")}))
    return out


def load_cord() -> list[Sample]:
    out = []
    for i, r in enumerate(_read_parquet(EXTERNAL / "cord" / "test.parquet")):
        gt = json.loads(r["ground_truth"])
        total = ((gt.get("gt_parse") or {}).get("total") or {})
        total = total.get("total_price") if isinstance(total, dict) else None
        lines = []
        for line in gt.get("valid_line") or []:
            words = line.get("words") or []
            if words:
                y = min(w["quad"]["y1"] for w in words)
                x = min(w["quad"]["x1"] for w in words)
                lines.append((y, x, " ".join(w["text"] for w in words)))
        text = "\n".join(t for _, _, t in sorted(lines))
        out.append(Sample(id=f"cord-{i:03d}", image=r["image"]["bytes"], ocr_text=text, gold={"total": total}))
    return out


LOADERS = {"sroie": load_sroie, "cord": load_cord}

# --------------------------------------------------------------------------- normalisation / scoring


def norm_company(s: Any) -> str | None:
    if not s:
        return None
    return re.sub(r"[^A-Z0-9]", "", str(s).upper()) or None


def norm_date(s: Any, dayfirst: bool = True) -> str | None:
    if not s:
        return None
    from dateutil import parser

    txt = str(s).strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", txt):
            return txt
        return parser.parse(txt, dayfirst=dayfirst, fuzzy=True).date().isoformat()
    except (ValueError, OverflowError):
        return None


def parse_money(s: Any) -> float | None:
    """Gold-label money parser: '193.00' -> 193.0, '60.000' / '1,591,600' -> 60000 / 1591600, 'RM 9.50' -> 9.5."""
    if s is None:
        return None
    if isinstance(s, int | float):
        return float(s)
    txt = re.sub(r"[^\d.,-]", "", str(s))
    if not re.search(r"\d", txt):
        return None
    if re.fullmatch(r"-?\d{1,3}([.,]\d{3})+", txt):
        return float(re.sub(r"[.,]", "", txt))
    if txt.count(",") and txt.count("."):
        txt = txt.replace(",", "") if txt.rfind(".") > txt.rfind(",") else txt.replace(".", "").replace(",", ".")
    else:
        txt = txt.replace(",", ".") if re.search(r",\d{2}$", txt) else txt.replace(",", "")
    try:
        return float(txt)
    except ValueError:
        return None


def score(pred: dict[str, Any], gold: dict[str, Any]) -> dict[str, bool | None]:
    """Per-field correctness; None when the gold label is absent/unparseable (field excluded)."""
    out: dict[str, bool | None] = {}
    if "merchant_name" in gold:
        g = norm_company(gold["merchant_name"])
        out["merchant_name"] = None if g is None else norm_company(pred.get("merchant_name")) == g
    if "receipt_date" in gold:
        g = norm_date(gold["receipt_date"])
        out["receipt_date"] = None if g is None else norm_date(pred.get("receipt_date"), dayfirst=False) == g
    if "total" in gold:
        g = parse_money(gold["total"])
        p = pred.get("total")
        out["total"] = None if g is None else (isinstance(p, int | float) and abs(float(p) - g) <= 0.01)
    return out


# --------------------------------------------------------------------------- pipelines


def _mime(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return "image/png"


class Extractor:
    def __init__(self, settings: Settings) -> None:
        from openai import AsyncAzureOpenAI

        self.cfg = settings
        self.deployment = settings.azure_openai_chat_deployment or ""
        self.client = AsyncAzureOpenAI(azure_endpoint=settings.azure_openai_endpoint,
                                       api_key=settings.azure_openai_api_key,
                                       api_version=settings.azure_openai_api_version,
                                       max_retries=settings.docflow_llm_max_retries, timeout=300)
        self.rf = {"type": "json_schema",
                   "json_schema": {"name": "ReceiptFields", "strict": True, "schema": strict_schema(ReceiptFields)}}

    async def llm(self, content: Any) -> tuple[dict[str, Any], dict[str, int]]:
        kw: dict[str, Any] = {}
        if "gpt-5" in self.deployment.lower() or self.cfg.docflow_reasoning_model:
            kw["reasoning_effort"] = self.cfg.docflow_reasoning_effort
        else:
            kw["temperature"] = 0
        r = await self.client.chat.completions.create(
            model=self.deployment, response_format=self.rf, max_completion_tokens=4000,
            messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}], **kw)
        u = r.usage
        cached = getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0
        usage = {"prompt": u.prompt_tokens, "completion": u.completion_tokens, "cached": cached}
        return json.loads(r.choices[0].message.content or "{}"), usage

    async def run(self, pipeline: str, s: Sample) -> tuple[dict[str, Any], dict[str, int], dict[str, Any]]:
        extra: dict[str, Any] = {}
        if pipeline == "vision":
            url = f"data:{_mime(s.image)};base64,{base64.b64encode(s.image).decode()}"
            pred, usage = await self.llm([{"type": "text", "text": "Extract the receipt fields."},
                                          {"type": "image_url", "image_url": {"url": url, "detail": "high"}}])
        elif pipeline == "ocr-text":
            pred, usage = await self.llm(f"<receipt_ocr>\n{s.ocr_text}\n</receipt_ocr>")
        elif pipeline == "di-layout":
            from docflow.ingest.docintel import to_markdown

            md = await to_markdown(s.image, self.cfg)
            extra["di_chars"] = len(md)
            pred, usage = await self.llm(f"<receipt_markdown>\n{md}\n</receipt_markdown>")
        elif pipeline == "di-receipt":
            from docflow.ingest.docintel import analyze, receipt_fields

            pred, usage = receipt_fields(await analyze(s.image, "prebuilt-receipt", self.cfg)), {}
        else:
            raise ValueError(f"unknown pipeline {pipeline}")
        return pred, usage, extra


# --------------------------------------------------------------------------- runner


def _price(deployment: str) -> tuple[float, float, float]:
    for key in sorted(PRICING, key=len, reverse=True):
        if key in deployment.lower():
            return PRICING[key]
    return (0.0, 0.0, 0.0)


async def run_benchmark(dataset: str, pipeline: str, *, limit: int | None = None, concurrency: int = 4,
                        settings: Settings | None = None) -> dict[str, Any]:
    cfg = settings or get_settings()
    samples = LOADERS[dataset]()[: limit or None]
    name = f"realdocs-{dataset}-{pipeline}"
    out_dir = RUNS_DIR / name
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "results.jsonl"
    done = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if not rec.get("error"):
                done[rec["id"]] = rec
    ex = Extractor(cfg)
    sem, lock = asyncio.Semaphore(concurrency), asyncio.Lock()
    todo = [s for s in samples if s.id not in done]
    print(f"[{name}] {len(samples)} receipts, {len(done)} cached, {len(todo)} to run")

    async def one(s: Sample) -> None:
        async with sem:
            t0 = time.perf_counter()
            rec: dict[str, Any] = {"id": s.id, "gold": s.gold}
            try:
                pred, usage, extra = await ex.run(pipeline, s)
                rec.update(pred=pred, usage=usage, fields=score(pred, s.gold), error=None, **extra)
            except Exception as e:  # recorded, retried on resume
                rec.update(pred=None, usage={}, fields={}, error=f"{type(e).__name__}: {str(e)[:300]}")
            rec["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            async with lock:
                done[s.id] = rec

    await asyncio.gather(*(one(s) for s in todo))
    recs = [done[s.id] for s in samples if s.id in done]
    path.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    summary = summarise(recs, _price(ex.deployment) if pipeline != "di-receipt" else (0.0, 0.0, 0.0))
    summary["meta"] = {"dataset": dataset, "pipeline": pipeline,
                       "llm": None if pipeline == "di-receipt" else ex.deployment,
                       "reasoning_effort": cfg.docflow_reasoning_effort}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def summarise(recs: list[dict[str, Any]], price: tuple[float, float, float]) -> dict[str, Any]:
    ok = [r for r in recs if not r.get("error")]
    fields = sorted({f for r in ok for f in r["fields"]})
    per_field = {}
    for f in fields:
        vals = [r["fields"][f] for r in ok if r["fields"].get(f) is not None]
        per_field[f] = {"accuracy": round(sum(vals) / len(vals), 4) if vals else None, "n": len(vals)}
    scored = [r for r in ok if any(v is not None for v in r["fields"].values())]
    all_ok = [all(v for v in r["fields"].values() if v is not None) for r in scored]
    p_in, p_cached, p_out = price
    tok = {k: sum(r["usage"].get(k, 0) for r in ok) for k in ("prompt", "cached", "completion")}
    cost = ((tok["prompt"] - tok["cached"]) * p_in + tok["cached"] * p_cached + tok["completion"] * p_out) / 1e6
    lat = sorted(r["latency_ms"] for r in ok) or [0.0]
    return {"n": len(recs), "errors": len(recs) - len(ok), "per_field": per_field,
            "all_fields_correct": round(sum(all_ok) / len(all_ok), 4) if all_ok else None,
            "latency_ms_p50": lat[len(lat) // 2], "latency_ms_p95": lat[min(len(lat) - 1, int(len(lat) * 0.95))],
            "tokens": tok, "llm_cost_usd": round(cost, 4)}
