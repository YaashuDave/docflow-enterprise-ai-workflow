"""Name -> implementation map for all tools (shared by MCP server, guard and oracle)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from docflow.retrieval.policy_index import get_policy_index
from docflow.tools import impl


def search_policy(query: str, top_k: int = 4) -> dict[str, Any]:
    return {"query": query, "clauses": get_policy_index().search(query, top_k=top_k)}


TOOLS: dict[str, Callable[..., dict[str, Any]]] = {
    "search_policy": search_policy,
    "lookup_vendor": impl.lookup_vendor,
    "get_purchase_order": impl.get_purchase_order,
    "check_duplicate_invoice": impl.check_duplicate_invoice,
    "check_budget": impl.check_budget,
    "get_employee": impl.get_employee,
    "convert_currency": impl.convert_currency,
    "screen_sanctions": impl.screen_sanctions,
    "check_sod_conflict": impl.check_sod_conflict,
    "get_contract": impl.get_contract,
}


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name not in TOOLS:
        raise KeyError(f"Unknown tool {name}")
    return TOOLS[name](**arguments)
