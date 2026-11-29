"""Repeatable evaluation runner.

* Deterministic dataset (seeded generator, versioned file) and fixed gold labels.
* Every run writes `runs/<name>/results.jsonl` (full trace + score per workflow), `summary.json`
  and `report.md`, so any number in the report can be traced to individual workflows.
* Resumable: already-scored workflow ids are skipped (rate limits / interruptions are cheap).
* Concurrency is bounded; all workflows share one Semantic Kernel kernel and one MCP session.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from docflow.config import PROJECT_ROOT, RUNS_DIR, Settings, get_settings
from docflow.evals.metrics import aggregate, score
from docflow.evals.report import write_report
from docflow.llm.factory import ChatModel
from docflow.pipeline.runtime import DocflowRuntime

DATASET = PROJECT_ROOT / "datasets" / "workflows_v1.jsonl"
DATASETS = {"dev": DATASET, "holdout": PROJECT_ROOT / "datasets" / "workflows_holdout_v1.jsonl"}


def load_dataset(path: Path = DATASET) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _git_rev() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT, capture_output=True,
                              text=True, timeout=5).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


async def run_eval(name: str, chat_model: ChatModel, *, settings: Settings | None = None,
                   limit: int | None = None, ids: list[str] | None = None, concurrency: int = 4,
                   control_guard: bool = True, notes: str = "", agent: str = "sk",
                   lc_model: Any = None, dataset: str = "dev") -> dict[str, Any]:
    cfg = settings or get_settings()
    ds_path = DATASETS[dataset]
    data = load_dataset(ds_path)
    if ids:
        data = [w for w in data if w["id"] in set(ids)]
    if limit:
        data = data[:limit]
    out = RUNS_DIR / name
    out.mkdir(parents=True, exist_ok=True)
    results_path = out / "results.jsonl"
    done: dict[str, dict[str, Any]] = {}
    if results_path.exists():
        for line in results_path.read_text(encoding="utf-8").splitlines():
            rec = json.loads(line)
            if not rec["score"]["error"]:  # errored workflows are retried on resume
                done[rec["score"]["id"]] = rec
    todo = [w for w in data if w["id"] not in done]
    print(f"[{name}] {len(data)} workflows, {len(done)} already scored, {len(todo)} to run "
          f"(model={chat_model.label}, agent={agent}, guard={control_guard}, concurrency={concurrency})", flush=True)

    t0 = time.perf_counter()
    lock = asyncio.Lock()
    sem = asyncio.Semaphore(concurrency)
    counter = {"n": 0, "ok": 0}

    if agent == "langgraph":
        from docflow.agents_alt.langgraph_runtime import LangGraphRuntime

        runtime: DocflowRuntime = LangGraphRuntime(cfg, chat_model, lc_model=lc_model, control_guard=control_guard)
    else:
        runtime = DocflowRuntime(cfg, chat_model, control_guard=control_guard)
    async with runtime as rt:
        async def one(wf: dict[str, Any]) -> None:
            async with sem:
                res = await rt.run(wf["document"], wf["id"])
            sc = score(res, wf)
            rec = {"result": res.model_dump(mode="json"), "score": sc}
            async with lock:
                done[wf["id"]] = rec
                with results_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
                counter["n"] += 1
                counter["ok"] += sc["task_correct"]
                if counter["n"] % 10 == 0 or counter["n"] == len(todo):
                    print(f"[{name}] {counter['n']}/{len(todo)} done, running task acc "
                          f"{counter['ok'] / counter['n']:.1%}, {time.perf_counter() - t0:.0f}s", flush=True)

        await asyncio.gather(*(one(w) for w in todo))

    # rewrite results file de-duplicated, in dataset order
    ordered = [done[w["id"]] for w in data if w["id"] in done]
    results_path.write_text("".join(json.dumps(r) + "\n" for r in ordered), encoding="utf-8")
    scores = [r["score"] for r in ordered]
    summary = aggregate(scores, chat_model.price())
    summary["meta"] = {
        "run": name, "model": chat_model.label, "model_name": chat_model.model_name,
        "reasoning_effort": cfg.docflow_reasoning_effort if chat_model.reasoning else None,
        "control_guard": control_guard, "agent_framework": "langgraph" if agent == "langgraph" else "semantic-kernel",
        "concurrency": concurrency, "git": _git_rev(),
        "dataset": ds_path.name, "dataset_sha256": hashlib.sha256(ds_path.read_bytes()).hexdigest()[:16],
        "finished_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "wall_clock_s": round(time.perf_counter() - t0, 1), "notes": notes,
        "price_per_mtok": chat_model.price(),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    write_report(out / "report.md", summary, scores)
    return summary
