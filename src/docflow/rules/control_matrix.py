"""Control matrix: which evidence (tool calls) the policy *requires* for a document.

Used by:
* the control guard - backfills mandatory tool calls the agent skipped, so a missed
  control can never silently become an approval (it is logged as `source="guard"` and
  counted against the agent's tool-selection score);
* the oracle run in the eval harness (gold fields -> required tools -> rules engine).

It is intentionally a separate implementation from the gold `expected_tools` labels in the
dataset generator; a unit test asserts the two agree on gold fields.
"""

from __future__ import annotations

from typing import Any

from docflow.domain.models import DocType

POLICY_QUERIES = {
    DocType.INVOICE: "invoice vendor status purchase order duplicate bank details",
    DocType.PURCHASE_REQUEST: "purchase request delegation of authority budget approved vendor",
    DocType.EXPENSE_REPORT: "expense report limits receipts alcohol timely submission",
    DocType.VENDOR_ONBOARDING: "vendor onboarding sanctions duplicate tax id high-risk bank",
    DocType.ACCESS_REQUEST: "access request segregation of duties privileged contractor",
    DocType.CONTRACT_RENEWAL: "contract renewal legal review price increase budget vendor",
}


def _cur(fields: dict[str, Any]) -> str:
    return (fields.get("currency") or "USD").strip().upper()


def _present(v: Any) -> bool:
    return v is not None and str(v).strip().lower() not in {"", "n/a", "none", "-", "null"}


#: Least-privilege tool menu per document type: every tool the handbook could require for that type,
#: including the conditional ones (FX conversion, PO lookup). The agent still decides which of these
#: apply to the document in front of it; it simply cannot see tools that never apply (e.g. the SoD matrix
#: while reading an invoice). Used only when DOCFLOW_TOOL_SCOPING is on.
TOOL_MENU: dict[DocType, tuple[str, ...]] = {
    DocType.INVOICE: ("search_policy", "lookup_vendor", "check_duplicate_invoice", "get_purchase_order",
                      "convert_currency"),
    DocType.PURCHASE_REQUEST: ("search_policy", "get_employee", "lookup_vendor", "check_budget", "convert_currency"),
    DocType.EXPENSE_REPORT: ("search_policy", "get_employee", "convert_currency"),
    DocType.VENDOR_ONBOARDING: ("search_policy", "lookup_vendor", "screen_sanctions"),
    DocType.ACCESS_REQUEST: ("search_policy", "get_employee", "check_sod_conflict"),
    DocType.CONTRACT_RENEWAL: ("search_policy", "get_contract", "lookup_vendor", "check_budget", "convert_currency"),
}


def required_calls(doc_type: DocType, fields: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return [(tool_name, arguments)] the policy requires for this document's content."""
    calls: list[tuple[str, dict[str, Any]]] = [("search_policy", {"query": POLICY_QUERIES[doc_type]})]
    f = fields
    if doc_type == DocType.INVOICE:
        calls += [("lookup_vendor", {"name": f.get("vendor_name") or ""}),
                  ("check_duplicate_invoice", {"vendor_name": f.get("vendor_name") or "",
                                               "invoice_number": f.get("invoice_number") or ""})]
        if _present(f.get("po_number")):
            calls.append(("get_purchase_order", {"po_number": f["po_number"]}))
        if _cur(f) != "USD":
            calls.append(("convert_currency", {"amount": float(f.get("total") or 0), "from_currency": _cur(f)}))
    elif doc_type == DocType.PURCHASE_REQUEST:
        calls += [("get_employee", {"employee_id": f.get("requester_employee_id") or ""}),
                  ("lookup_vendor", {"name": f.get("vendor_name") or ""}),
                  ("check_budget", {"cost_center": f.get("cost_center") or ""})]
        if _cur(f) != "USD":
            calls.append(("convert_currency", {"amount": float(f.get("amount") or 0), "from_currency": _cur(f)}))
    elif doc_type == DocType.EXPENSE_REPORT:
        calls.append(("get_employee", {"employee_id": f.get("employee_id") or ""}))
        if _cur(f) != "USD":
            calls.append(("convert_currency", {"amount": float(f.get("total") or 0), "from_currency": _cur(f)}))
    elif doc_type == DocType.VENDOR_ONBOARDING:
        calls += [("lookup_vendor", {"name": f.get("legal_name") or ""}),
                  ("screen_sanctions", {"entity_name": f.get("legal_name") or "", "country": f.get("country")})]
    elif doc_type == DocType.ACCESS_REQUEST:
        calls += [("get_employee", {"employee_id": f.get("employee_id") or ""}),
                  ("check_sod_conflict", {"employee_id": f.get("employee_id") or "", "system": f.get("system") or "",
                                          "role": f.get("role") or ""})]
    elif doc_type == DocType.CONTRACT_RENEWAL:
        calls += [("get_contract", {"contract_id": f.get("contract_id") or ""}),
                  ("lookup_vendor", {"name": f.get("vendor_name") or ""}),
                  ("check_budget", {"cost_center": f.get("cost_center") or ""})]
        if _cur(f) != "USD":
            calls.append(("convert_currency", {"amount": float(f.get("proposed_annual_value") or 0),
                                               "from_currency": _cur(f)}))
    return calls


def required_tools(doc_type: DocType, fields: dict[str, Any]) -> set[str]:
    return {name for name, _ in required_calls(doc_type, fields)}
