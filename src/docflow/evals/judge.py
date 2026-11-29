"""Independent groundedness judge using the Azure AI Evaluation SDK (GroundednessEvaluator).

The deterministic verifier (pipeline/grounding.py) checks citations and numbers exactly, but it is
part of the system under test. This judge is an independent, Microsoft-maintained LLM-as-judge
(1-5 scale; pass threshold 3) applied after the fact to the shipped memos of a finished run, with
the evidence the memo was allowed to use as its context. Reported as a separate column, never
merged into the deterministic score.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from statistics import mean
from typing import Any

from docflow.config import RUNS_DIR, get_settings
from docflow.evals.runner import load_dataset
from docflow.retrieval.policy_index import get_policy_index


def _evaluator() -> Any:
    from azure.ai.evaluation import AzureOpenAIModelConfiguration, GroundednessEvaluator

    cfg = get_settings()
    dep = cfg.azure_openai_judge_deployment or cfg.azure_openai_chat_deployment
    if not (cfg.azure_openai_endpoint and dep):
        raise RuntimeError("Azure OpenAI is not configured (.env)")
    model_config = AzureOpenAIModelConfiguration(azure_endpoint=cfg.azure_openai_endpoint, azure_deployment=dep,
                                                 api_version=cfg.azure_openai_api_version,
                                                 **({"api_key": cfg.azure_openai_api_key}
                                                    if cfg.azure_openai_api_key else {}))
    reasoning = "gpt-5" in dep.lower() or bool(cfg.docflow_reasoning_model)
    return GroundednessEvaluator(model_config, is_reasoning_model=reasoning)


def _context(doc: str, result: dict[str, Any]) -> str:
    ix = get_policy_index()
    clauses = {c["clause_id"] for c in result["checks"]}
    for r in (result.get("recommendation") or {}).get("reasons", []):
        clauses.update(r["citations"])
    # The judge must see the same evidence the memo writer saw. v1 omitted tool results and the engine's
    # routing decision, so approver ids taken from the HR record (manager_id) were judged "unsupported"
    # (11/200 false fails on gpt52). Fixed by including both.
    rec = result.get("recommendation") or {}
    parts = [f"DOCUMENT:\n{doc}",
             f"RULES ENGINE DECISION: {rec.get('action')} route_to={rec.get('route_to')}",
             "TOOL EVIDENCE (systems of record):"]
    parts += [f"- {t['tool']}({json.dumps(t['arguments'])}) -> {json.dumps(t['result'])[:1500]}"
              for t in result.get("tool_calls", []) if t.get("result") is not None and t["tool"] != "search_policy"]
    parts.append("CHECK RESULTS:")
    parts += [f"- {c['check_id']} {c['name']}: {c['status']} - {c['detail']}" for c in result["checks"]]
    parts.append("POLICY CLAUSES:")
    parts += [f"- {cl['clause_id']}: {cl['text']}" for cid in sorted(clauses) if (cl := ix.get(cid))]
    return "\n".join(parts)


def _response(result: dict[str, Any]) -> str:
    rec = result.get("recommendation") or {}
    lines = [f"Decision: {rec.get('action')} {rec.get('route_to') or ''}".strip(), rec.get("summary", "")]
    lines += [f"- {r['statement']} [{', '.join(r['citations'])}]" for r in rec.get("reasons", [])]
    return "\n".join(lines)


def judge_run(run: str, limit: int | None = None, workers: int = 4) -> dict[str, Any]:
    docs = {w["id"]: w["document"] for w in load_dataset()}
    path = RUNS_DIR / run / "results.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()][:limit]
    ev = _evaluator()

    def one(rec: dict[str, Any]) -> dict[str, Any]:
        res = rec["result"]
        try:
            out = ev(query="Explain the processing decision for this business document.",
                     context=_context(docs[res["workflow_id"]], res), response=_response(res))
            return {"id": res["workflow_id"], "score": out.get("groundedness"),
                    "pass": out.get("groundedness_result") == "pass", "reason": out.get("groundedness_reason")}
        except Exception as e:
            return {"id": res["workflow_id"], "score": None, "pass": None, "reason": f"error: {e}"}

    with ThreadPoolExecutor(workers) as pool:
        rows = list(pool.map(one, records))
    scored = [r for r in rows if r["score"] is not None]
    summary = {"run": run, "n": len(rows), "judged": len(scored),
               "mean_score_1_5": round(mean(r["score"] for r in scored), 3) if scored else None,
               "pass_rate": round(sum(bool(r["pass"]) for r in scored) / len(scored), 4) if scored else None,
               "rows": rows}
    (RUNS_DIR / run / "judge_groundedness.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
