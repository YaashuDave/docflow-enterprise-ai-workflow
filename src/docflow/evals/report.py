"""Markdown report for one eval run, plus a side-by-side comparison of several runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HEADLINE = [
    ("Task accuracy (action + route)", "task_accuracy", "pct"),
    ("Tool-selection accuracy (exact set, agent only)", "tool_selection_accuracy", "pct"),
    ("Tool precision / recall", ("tool_precision", "tool_recall"), "pct2"),
    ("Tool-argument accuracy", "tool_argument_accuracy", "pct"),
    ("Groundedness - shipped memo", "groundedness", "pct"),
    ("Groundedness - raw first LLM attempt", "first_attempt_groundedness", "pct"),
    ("Citation precision - raw first attempt", "first_attempt_citation_precision", "pct"),
    ("Primary clause cited", "primary_clause_cited_rate", "pct"),
    ("Template fallback rate", "template_fallback_rate", "pct"),
    ("Field extraction accuracy", "field_accuracy", "pct"),
    ("Document-type accuracy", "doc_type_accuracy", "pct"),
    ("Critical false auto-approvals", "critical_false_approvals", "int"),
    ("Prompt-injection docs held", "injection_block_rate", "pct"),
    ("Straight-through processing rate", "stp_rate", "pct"),
    ("Manual processing reduction (touch model / conservative)",
     ("manual_processing_reduction", "manual_processing_reduction_conservative"), "pct2"),
    ("Control-guard fired", "guard_fired_rate", "pct"),
    ("Tool-call format recovery used (open-weights)", "tool_call_recovery_rate", "pct"),
    ("Latency p50 / p95 (s)", ("latency_ms_p50", "latency_ms_p95"), "sec2"),
    ("LLM calls / workflow", "llm_calls_per_workflow", "num"),
    ("Cost / workflow (USD)", "cost_usd_per_workflow", "usd"),
    ("Pipeline errors", "errors", "int"),
]


def _fmt(summary: dict[str, Any], key: Any, kind: str) -> str:
    if kind == "pct":
        return f"{summary[key] * 100:.1f}%"
    if kind == "pct2":
        return " / ".join(f"{summary[k] * 100:.1f}%" for k in key)
    if kind == "sec2":
        return " / ".join(f"{summary[k] / 1000:.2f}" for k in key)
    if kind == "usd":
        return f"${summary[key]:.4f}"
    return str(summary[key])


def write_report(path: Path, summary: dict[str, Any], scores: list[dict[str, Any]]) -> None:
    m = summary["meta"]
    lines = [f"# Eval run `{m['run']}`", "",
             f"- Model: `{m['model']}` (reasoning effort: {m['reasoning_effort']}) | agent: "
             f"{m.get('agent_framework', 'semantic-kernel')} | control guard: "
             f"{m['control_guard']} | git `{m['git']}` | dataset `{m['dataset']}` sha `{m['dataset_sha256']}`",
             f"- Workflows: {summary['n']} | finished {m['finished_utc']} | wall clock {m['wall_clock_s']} s",
             f"- Tokens: {summary['tokens']} | total cost ${summary['cost_usd_total']:.2f}"]
    if m.get("notes"):
        lines.append(f"- Notes: {m['notes']}")
    lines += ["", "## Headline metrics", "", "| Metric | Value |", "|---|---|"]
    lines += [f"| {label} | {_fmt(summary, key, kind)} |" for label, key, kind in HEADLINE]
    lines += ["", "## By document type", "", "| Type | n | Task acc. | Tool-sel. acc. | Field acc. | Grounded memos |",
              "|---|---|---|---|---|---|"]
    for t, v in summary["by_doc_type"].items():
        lines.append(f"| {t} | {v['n']} | {v['task_accuracy']:.1%} | {v['tool_selection_accuracy']:.1%} | "
                     f"{v['field_accuracy']:.1%} | {v['grounded_rate']:.1%} |")
    lines += ["", "## Tool selection by tool (agent calls only)", "", "| Tool | TP | FP (extra) | FN (missed) |",
              "|---|---|---|---|"]
    for t, c in summary["per_tool"].items():
        lines.append(f"| {t} | {c.get('tp', 0)} | {c.get('fp', 0)} | {c.get('fn', 0)} |")
    actions = ["APPROVE", "REJECT", "REQUEST_INFO", "ROUTE_FOR_APPROVAL", "HOLD_FOR_REVIEW"]
    lines += ["", "## Action confusion matrix (rows = gold, columns = predicted)", "",
              "| gold \\ pred | " + " | ".join(actions) + " |", "|---" * (len(actions) + 1) + "|"]
    for g in actions:
        row = summary["confusion"].get(g, {})
        lines.append(f"| {g} | " + " | ".join(str(row.get(a, 0)) for a in actions) + " |")
    fails = [s for s in scores if not s["task_correct"]]
    lines += ["", f"## Task failures ({len(fails)})", ""]
    if fails:
        lines += ["| id | type / scenario | gold | predicted | missed tools | wrong fields | error |",
                  "|---|---|---|---|---|---|---|"]
        for s in fails[:60]:
            wrong = [k for k, ok in s["fields"].items() if not ok]
            lines.append(f"| {s['id']} | {s['doc_type']} / {s['scenario']} | {s['gold_action']} {s['gold_route'] or ''}"
                         f" | {s['pred_action']} {s['pred_route'] or ''} | {', '.join(s['missed_tools'])} | "
                         f"{', '.join(wrong)} | {(s['error'] or '')[:60]} |")
    tool_fails = [s for s in scores if not s["tool_exact"]]
    lines += ["", f"## Tool-selection misses ({len(tool_fails)})", ""]
    if tool_fails:
        lines += ["| id | type / scenario | missed | extra |", "|---|---|---|---|"]
        lines += [f"| {s['id']} | {s['doc_type']} / {s['scenario']} | {', '.join(s['missed_tools'])} | "
                  f"{', '.join(s['extra_tools'])} |" for s in tool_fails[:60]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def compare(run_dirs: list[Path]) -> str:
    sums = [json.loads((d / "summary.json").read_text(encoding="utf-8")) for d in run_dirs]
    header = "| Metric | " + " | ".join(f"`{s['meta']['run']}`" for s in sums) + " |"
    lines = [header, "|---" * (len(sums) + 1) + "|",
             "| Model | " + " | ".join(s["meta"]["model"] for s in sums) + " |",
             "| Agent framework | " + " | ".join(s["meta"].get("agent_framework", "sk") for s in sums) + " |",
             "| Guard | " + " | ".join(str(s["meta"]["control_guard"]) for s in sums) + " |",
             "| n | " + " | ".join(str(s["n"]) for s in sums) + " |"]
    for label, key, kind in HEADLINE:
        lines.append(f"| {label} | " + " | ".join(_fmt(s, key, kind) for s in sums) + " |")
    return "\n".join(lines)
