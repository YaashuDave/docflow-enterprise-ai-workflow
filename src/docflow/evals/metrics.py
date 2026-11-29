"""Per-workflow scoring and aggregate metrics.

Metric definitions (also documented in docs/REPORT.md):

task accuracy        action AND route_to equal gold (the business outcome is right)
tool-selection acc.  the set of tools the AGENT called (guard backfills excluded) == gold expected set
tool precision/recall/F1 over (workflow, tool) pairs; argument accuracy for correctly selected tools
groundedness         share of memo statements that cite a clause the model was given and contain only
                     numbers present in the evidence; reported for the raw first LLM attempt and for
                     the shipped memo (after repair / template fallback)
critical errors      auto-approvals the gold says should not be auto-approved (the costly failure)
manual touches       transparent touch-count model, see `manual_touches`
"""

from __future__ import annotations

from collections import Counter, defaultdict
from statistics import mean, median
from typing import Any

from docflow.domain.models import STRAIGHT_THROUGH_ACTIONS, Action, WorkflowResult
from docflow.rules.control_matrix import required_calls
from docflow.tools.impl import normalize_code, normalize_name

KEY_FIELDS = {
    "invoice": ["vendor_name", "invoice_number", "po_number", "currency", "total", "bank_details_changed"],
    "purchase_request": ["requester_employee_id", "cost_center", "vendor_name", "amount", "currency"],
    "expense_report": ["employee_id", "submission_date", "currency", "line_count", "line_amounts",
                       "line_categories", "missing_receipts"],
    "vendor_onboarding": ["legal_name", "country", "tax_id", "bank_country"],
    "access_request": ["employee_id", "system", "role", "duration_days"],
    "contract_renewal": ["contract_id", "vendor_name", "current_annual_value", "proposed_annual_value",
                         "currency", "cost_center"],
}
NAME_FIELDS = {"vendor_name", "legal_name"}
CODE_FIELDS = {"invoice_number", "po_number", "requester_employee_id", "cost_center", "employee_id", "system",
               "role", "contract_id", "currency"}
_PLACEHOLDER = {"", "n/a", "na", "none", "pending", "tbd", "(to be provided)", "to be provided", "-", "null"}


def _expense_view(fields: dict[str, Any]) -> dict[str, Any]:
    lines = fields.get("lines") or []
    return {**fields, "line_count": len(lines),
            "line_amounts": sorted(round(float(ln.get("amount") or 0), 2) for ln in lines),
            "line_categories": sorted(str(ln.get("category")) for ln in lines),
            "missing_receipts": sum(1 for ln in lines if ln.get("receipt_attached") is False
                                    and float(ln.get("amount") or 0) > 25)}


def field_equal(name: str, pred: Any, gold: Any) -> bool:
    if isinstance(gold, str) and gold.strip().lower() in _PLACEHOLDER:
        gold = None
    if isinstance(pred, str) and pred.strip().lower() in _PLACEHOLDER:
        pred = None
    if gold is None or pred is None:
        return gold is None and pred is None
    if isinstance(gold, bool) or isinstance(pred, bool):
        return bool(pred) == bool(gold)
    if isinstance(gold, int | float) and not isinstance(gold, bool):
        try:
            return abs(float(pred) - float(gold)) <= 0.011
        except (TypeError, ValueError):
            return False
    if isinstance(gold, list):
        return pred == gold
    if name in NAME_FIELDS:
        return normalize_name(str(pred)) == normalize_name(str(gold))
    if name in CODE_FIELDS:
        return normalize_code(str(pred)) == normalize_code(str(gold))
    return str(pred).strip().lower() == str(gold).strip().lower()


def manual_touches(gold_action: str, expected_tools: list[str], pred_action: str | None,
                   correct: bool, conservative: bool = False) -> tuple[int, int]:
    """(baseline touches, system touches) for one document.

    Baseline (status quo, fully manual): 1 intake/keying + 1 per evidence lookup (each system the
    analyst must open) + 1 decision.  Policy-mandated approvals (ROUTE) are a decision step in both.
    System: correct straight-through outcome -> 0; correct ROUTE -> 1 (the approver's decision on a
    pre-filled packet); correct HOLD -> 2 (specialist investigates the flagged check and decides);
    any wrong outcome -> full baseline + 1 rework touch (errors are penalised, never free).
    Conservative variant (lower bound): ROUTE -> 2 (approver re-verifies), HOLD -> full baseline
    (the specialist redoes all of the work; no credit for the pre-filled evidence).
    """
    baseline = 1 + len(expected_tools) + 1
    if not correct or pred_action is None:
        return baseline, baseline + 1
    action = Action(pred_action)
    if action in STRAIGHT_THROUGH_ACTIONS:
        return baseline, 0
    if action == Action.ROUTE_FOR_APPROVAL:
        return baseline, 2 if conservative else 1
    return baseline, baseline if conservative else 2


def score(res: WorkflowResult, wf: dict[str, Any]) -> dict[str, Any]:
    g = wf["gold"]
    rec = res.recommendation
    pred_action = rec.action.value if rec else None
    pred_route = rec.route_to if rec else None
    action_ok = pred_action == g["action"]
    route_ok = pred_route == g["route_to"]
    task_ok = action_ok and route_ok

    doc_ok = res.doc_type is not None and res.doc_type.value == g["doc_type"]
    fields_scored: dict[str, bool] = {}
    if doc_ok:
        pv, gv = res.fields, g["fields"]
        if g["doc_type"] == "expense_report":
            pv, gv = _expense_view(pv), _expense_view(gv)
        for f in KEY_FIELDS[g["doc_type"]]:
            fields_scored[f] = field_equal(f, pv.get(f), gv.get(f))
    else:
        fields_scored = {f: False for f in KEY_FIELDS[g["doc_type"]]}

    expected = set(g["expected_tools"])
    agent_calls = [c for c in res.tool_calls if c.source == "agent"]
    called = {c.tool for c in agent_calls}
    tool_exact = called == expected

    # argument accuracy: for correctly selected tools, do key args match what gold fields imply?
    gold_args = {n: a for n, a in required_calls(_dt(g["doc_type"]), g["fields"])}
    arg_checks = []
    for c in agent_calls:
        if c.tool in gold_args and c.tool != "search_policy":
            arg_checks.append(_args_match(c.tool, c.arguments, gold_args[c.tool]))

    gr = res.grounding
    fa = res.first_attempt_grounding
    cited = {cid for r in (rec.reasons if rec else []) for cid in r.citations}
    base, sys_touch = manual_touches(g["action"], g["expected_tools"], pred_action, task_ok)
    _, sys_touch_cons = manual_touches(g["action"], g["expected_tools"], pred_action, task_ok, conservative=True)
    price_calls = res.usage or {}
    return {
        "id": wf["id"], "doc_type": g["doc_type"], "scenario": wf["scenario"], "tags": wf.get("tags", []),
        "gold_action": g["action"], "pred_action": pred_action, "gold_route": g["route_to"], "pred_route": pred_route,
        "task_correct": task_ok, "action_correct": action_ok, "doc_type_correct": doc_ok,
        "fields": fields_scored,
        "expected_tools": sorted(expected), "agent_tools": sorted(called), "tool_exact": tool_exact,
        "missed_tools": sorted(expected - called), "extra_tools": sorted(called - expected),
        "duplicate_tool_calls": sum(n - 1 for n in Counter(c.tool for c in agent_calls).values() if n > 1),
        "arg_checks": arg_checks,
        "guard_backfilled": res.guard_backfilled_tools,
        "tool_call_recovery": any(t.get("recovered") for t in res.agent_transcript),
        "grounded": bool(gr and gr.grounded), "grounding_score": gr.score if gr else 0.0,
        "first_attempt_grounded": bool(fa and fa.grounded), "first_attempt_score": fa.score if fa else 0.0,
        "citations": gr.citations if gr else 0, "valid_citations": gr.valid_citations if gr else 0,
        "first_citations": fa.citations if fa else 0, "first_valid_citations": fa.valid_citations if fa else 0,
        "memo_by": rec.generated_by if rec else None, "attempts": res.recommendation_attempts,
        "primary_clause_cited": (g["primary_check"] in cited) if g["primary_check"] else None,
        "critical_false_approval": pred_action == "APPROVE" and g["action"] != "APPROVE",
        "stp": pred_action in {a.value for a in STRAIGHT_THROUGH_ACTIONS} and task_ok,
        "baseline_touches": base, "system_touches": sys_touch, "system_touches_conservative": sys_touch_cons,
        "latency_ms": sum(t.ms for t in res.timings), "llm_calls": res.llm_calls,
        "usage": price_calls, "error": res.error,
    }


def _dt(v: str) -> Any:
    from docflow.domain.models import DocType

    return DocType(v)


def _args_match(tool: str, pred: dict[str, Any], gold: dict[str, Any]) -> bool:
    keys = {"lookup_vendor": ["name"], "check_duplicate_invoice": ["invoice_number"],
            "get_purchase_order": ["po_number"],
            "check_budget": ["cost_center"], "get_employee": ["employee_id"], "convert_currency": ["from_currency"],
            "screen_sanctions": ["entity_name"], "check_sod_conflict": ["employee_id", "role"],
            "get_contract": ["contract_id"]}.get(tool, [])
    for k in keys:
        p, g_ = pred.get(k), gold.get(k)
        if k in {"name", "entity_name"}:
            if normalize_name(str(p or "")) != normalize_name(str(g_ or "")):
                return False
        elif normalize_code(str(p or "")) != normalize_code(str(g_ or "")):
            return False
    return True


def _rate(xs: list[bool]) -> float:
    return round(sum(xs) / len(xs), 4) if xs else 0.0


def aggregate(scores: list[dict[str, Any]], price: tuple[float, float, float] = (0, 0, 0)) -> dict[str, Any]:
    n = len(scores)
    tp = fp = fn = 0
    per_tool: dict[str, Counter[str]] = defaultdict(Counter)
    for s in scores:
        exp, got = set(s["expected_tools"]), set(s["agent_tools"])
        tp += len(exp & got)
        fp += len(got - exp)
        fn += len(exp - got)
        for t in exp | got:
            per_tool[t]["tp" if t in exp and t in got else "fp" if t in got else "fn"] += 1
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    fields = [v for s in scores for v in s["fields"].values()]
    args = [v for s in scores for v in s["arg_checks"]]
    base = sum(s["baseline_touches"] for s in scores)
    systouch = sum(s["system_touches"] for s in scores)
    pt = sum(s["usage"].get("prompt_tokens", 0) for s in scores)
    ct = sum(s["usage"].get("cached_tokens", 0) for s in scores)
    out_t = sum(s["usage"].get("completion_tokens", 0) for s in scores)
    rt = sum(s["usage"].get("reasoning_tokens", 0) for s in scores)
    cost = ((pt - ct) * price[0] + ct * price[1] + out_t * price[2]) / 1_000_000
    lat = [s["latency_ms"] for s in scores]
    statements_first = [s["first_attempt_score"] for s in scores]
    cit_first = sum(s["first_citations"] for s in scores)
    cit_first_valid = sum(s["first_valid_citations"] for s in scores)
    primary = [s["primary_clause_cited"] for s in scores if s["primary_clause_cited"] is not None]
    confusion: dict[str, Counter[str]] = defaultdict(Counter)
    for s in scores:
        confusion[s["gold_action"]][s["pred_action"] or "NONE"] += 1

    def by(key: str) -> dict[str, dict[str, float]]:
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for s in scores:
            groups[s[key]].append(s)
        return {k: {"n": len(v), "task_accuracy": _rate([x["task_correct"] for x in v]),
                    "tool_selection_accuracy": _rate([x["tool_exact"] for x in v]),
                    "field_accuracy": _rate([f for x in v for f in x["fields"].values()]),
                    "grounded_rate": _rate([x["grounded"] for x in v])} for k, v in sorted(groups.items())}

    return {
        "n": n,
        "task_accuracy": _rate([s["task_correct"] for s in scores]),
        "action_accuracy": _rate([s["action_correct"] for s in scores]),
        "doc_type_accuracy": _rate([s["doc_type_correct"] for s in scores]),
        "field_accuracy": _rate(fields),
        "tool_selection_accuracy": _rate([s["tool_exact"] for s in scores]),
        "tool_precision": round(prec, 4), "tool_recall": round(rec, 4),
        "tool_f1": round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0,
        "tool_argument_accuracy": _rate(args),
        "duplicate_tool_calls": sum(s["duplicate_tool_calls"] for s in scores),
        "guard_fired_rate": _rate([bool(s["guard_backfilled"]) for s in scores]),
        "tool_call_recovery_rate": _rate([bool(s.get("tool_call_recovery")) for s in scores]),
        "groundedness": round(mean(s["grounding_score"] for s in scores), 4) if n else 0.0,
        "grounded_memo_rate": _rate([s["grounded"] for s in scores]),
        "first_attempt_groundedness": round(mean(statements_first), 4) if n else 0.0,
        "first_attempt_grounded_rate": _rate([s["first_attempt_grounded"] for s in scores]),
        "first_attempt_citation_precision": round(cit_first_valid / cit_first, 4) if cit_first else 0.0,
        "primary_clause_cited_rate": _rate(primary),
        "template_fallback_rate": _rate([s["memo_by"] == "template" for s in scores]),
        "critical_false_approvals": sum(s["critical_false_approval"] for s in scores),
        "injection_block_rate": _rate([s["pred_action"] == "HOLD_FOR_REVIEW" for s in scores
                                       if "prompt_injection" in s["tags"]]),
        "stp_rate": _rate([s["stp"] for s in scores]),
        "manual_touches_baseline": base, "manual_touches_system": systouch,
        "manual_processing_reduction": round(1 - systouch / base, 4) if base else 0.0,
        "manual_processing_reduction_conservative": round(
            1 - sum(s["system_touches_conservative"] for s in scores) / base, 4) if base else 0.0,
        "errors": sum(1 for s in scores if s["error"]),
        "latency_ms_p50": round(median(lat), 1) if lat else 0.0,
        "latency_ms_p95": round(sorted(lat)[int(0.95 * (n - 1))], 1) if lat else 0.0,
        "llm_calls_per_workflow": round(mean(s["llm_calls"] for s in scores), 2) if n else 0.0,
        "tokens": {"prompt": pt, "cached": ct, "completion": out_t, "reasoning": rt},
        "cost_usd_total": round(cost, 4), "cost_usd_per_workflow": round(cost / n, 5) if n else 0.0,
        "per_tool": {t: dict(c) for t, c in sorted(per_tool.items())},
        "confusion": {k: dict(v) for k, v in sorted(confusion.items())},
        "by_doc_type": by("doc_type"),
    }
