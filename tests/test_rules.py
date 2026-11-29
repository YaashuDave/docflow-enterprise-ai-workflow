"""Hand-written cases per policy clause - the rules engine is the auditable core."""

from __future__ import annotations

from typing import Any

from docflow.domain.models import Action, CheckStatus, DocType, ToolCallRecord
from docflow.rules.control_matrix import required_calls
from docflow.rules.engine import Facts, evaluate
from docflow.tools.registry import call_tool


def facts_for(doc_type: DocType, fields: dict[str, Any], skip: set[str] = frozenset()) -> Facts:
    calls = [ToolCallRecord(tool=n, arguments=a, result=call_tool(n, a))
             for n, a in required_calls(doc_type, fields) if n not in skip]
    return Facts.from_tool_calls(calls)


INV = {"vendor_name": "Northwind Logistics LLC", "invoice_number": "NEW-1", "po_number": None, "currency": "USD",
       "total": 1200.0, "bank_details_changed": False}


def decide(doc_type: DocType, fields: dict[str, Any], **kw: Any):
    return evaluate(doc_type, fields, facts_for(doc_type, fields, kw.pop("skip", set())), **kw)


def test_small_non_po_invoice_is_approved() -> None:
    d = decide(DocType.INVOICE, INV)
    assert d.action == Action.APPROVE and d.primary_check is None


def test_non_po_invoice_over_5000_requests_po() -> None:
    d = decide(DocType.INVOICE, {**INV, "total": 7000.0})
    assert (d.action, d.primary_check) == (Action.REQUEST_INFO, "AP-2")


def test_foreign_currency_crosses_threshold_after_conversion() -> None:
    d = decide(DocType.INVOICE, {**INV, "vendor_name": "Litware Software GmbH", "currency": "EUR", "total": 4800.0})
    assert (d.action, d.primary_check) == (Action.REQUEST_INFO, "AP-2")  # 4,800 EUR = 5,184 USD


def test_bank_change_holds() -> None:
    assert decide(DocType.INVOICE, {**INV, "bank_details_changed": True}).primary_check == "AP-5"


def test_duplicate_rejects_and_outranks_holds() -> None:
    from docflow.tools.impl import default_store

    paid = next(p for p in default_store().paid if p["amount"] <= 5000)
    f = {**INV, "vendor_name": paid["vendor_name"], "invoice_number": paid["invoice_number"],
         "bank_details_changed": True}
    d = decide(DocType.INVOICE, f)
    assert (d.action, d.primary_check) == (Action.REJECT, "AP-4")


def test_po_from_another_vendor_holds() -> None:
    from docflow.tools.impl import default_store

    po = next(p for p in default_store().pos.values() if p["status"] == "OPEN" and p["vendor_id"] != "V-1002")
    d = decide(DocType.INVOICE, {**INV, "po_number": po["po_number"], "total": 100.0})
    assert (d.action, d.primary_check) == (Action.HOLD_FOR_REVIEW, "AP-3")


def test_missing_evidence_fails_closed() -> None:
    d = decide(DocType.INVOICE, INV, skip={"check_duplicate_invoice"})
    assert d.action == Action.HOLD_FOR_REVIEW
    assert any(c.check_id == "AP-4" and c.status == CheckStatus.MISSING_EVIDENCE for c in d.checks)


def test_security_flag_overrides_everything() -> None:
    d = decide(DocType.INVOICE, INV, security_flags=["instruction override"])
    assert (d.action, d.primary_check) == (Action.HOLD_FOR_REVIEW, "SEC-1")


def test_purchase_request_delegation_of_authority_tiers() -> None:
    base = {"requester_employee_id": "E-1019", "cost_center": "CC-120", "vendor_name": "Fabrikam Industrial Supply",
            "amount": 500.0, "currency": "USD"}
    from docflow.tools.impl import get_employee

    emp = get_employee("E-1019")["employee"]
    assert decide(DocType.PURCHASE_REQUEST, base).action == Action.APPROVE
    assert decide(DocType.PURCHASE_REQUEST, {**base, "amount": 5000.0}).route_to == emp["manager_id"]
    assert decide(DocType.PURCHASE_REQUEST, {**base, "amount": 20000.0}).route_to == emp["director_id"]
    assert decide(DocType.PURCHASE_REQUEST, {**base, "amount": 90000.0}).route_to == "CFO"
    over = decide(DocType.PURCHASE_REQUEST, {**base, "cost_center": "CC-160", "amount": 9000.0})
    assert (over.action, over.primary_check) == (Action.REJECT, "PR-2")


def _expense(lines: list[dict[str, Any]], submitted: str = "2026-04-10") -> dict[str, Any]:
    return {"employee_id": "E-1019", "submission_date": submitted, "currency": "USD", "lines": lines, "total": None}


def test_expense_rules() -> None:
    ok = [{"date": "2026-04-01", "category": "meals", "amount": 40.0, "receipt_attached": True}]
    assert decide(DocType.EXPENSE_REPORT, _expense(ok)).action == Action.APPROVE
    parking = [*ok, {"date": "2026-04-01", "category": "transport", "amount": 12.0, "receipt_attached": False}]
    assert decide(DocType.EXPENSE_REPORT, _expense(parking)).action == Action.APPROVE  # <= USD 25 needs none
    no_rcpt = [*ok, {"date": "2026-04-01", "category": "other", "amount": 60.0, "receipt_attached": False}]
    assert decide(DocType.EXPENSE_REPORT, _expense(no_rcpt)).primary_check == "EXP-2"
    booze = [*ok, {"date": "2026-04-01", "category": "alcohol", "amount": 30.0, "receipt_attached": True}]
    assert decide(DocType.EXPENSE_REPORT, _expense(booze)).action == Action.REJECT
    late = decide(DocType.EXPENSE_REPORT, _expense(ok, submitted="2026-07-15"))
    assert (late.action, late.primary_check) == (Action.ROUTE_FOR_APPROVAL, "EXP-4")
    big_meal = [{"date": "2026-04-01", "category": "meals", "amount": 120.0, "receipt_attached": True}]
    assert decide(DocType.EXPENSE_REPORT, _expense(big_meal)).primary_check == "EXP-1"


def test_vendor_onboarding_rules() -> None:
    base = {"legal_name": "Aurora Robotics Inc.", "country": "United States", "tax_id": "12-3456789",
            "bank_country": "United States"}
    assert decide(DocType.VENDOR_ONBOARDING, base).action == Action.APPROVE
    assert decide(DocType.VENDOR_ONBOARDING, {**base, "tax_id": "pending"}).primary_check == "VEN-3"
    assert decide(DocType.VENDOR_ONBOARDING, {**base, "bank_country": "Cyprus"}).primary_check == "VEN-5"
    assert decide(DocType.VENDOR_ONBOARDING, {**base, "legal_name": "Meridian Steel Works"}).primary_check == "VEN-2"
    assert decide(DocType.VENDOR_ONBOARDING, {**base, "legal_name": "Kestrel Dynamics FZE"}).primary_check == "VEN-1"


def test_access_privileged_routes_to_system_owner() -> None:
    d = decide(DocType.ACCESS_REQUEST, {"employee_id": "E-1019", "system": "AWS_PROD", "role": "DBA",
                                        "duration_days": 30})
    assert d.action == Action.ROUTE_FOR_APPROVAL and d.route_to and d.route_to.startswith("E-")


def test_contract_legal_outranks_procurement() -> None:
    from docflow.tools.impl import default_store

    c = next(c for c in default_store().contracts.values() if c["annual_value"] == 96_000
             and default_store().find_vendor(c["vendor_name"])[0]["status"] == "ACTIVE")
    d = decide(DocType.CONTRACT_RENEWAL, {"contract_id": c["contract_id"], "vendor_name": c["vendor_name"],
                                          "current_annual_value": 96000.0, "proposed_annual_value": 120000.0,
                                          "currency": "USD", "cost_center": "CC-120"})
    assert (d.action, d.route_to) == (Action.ROUTE_FOR_APPROVAL, "LEGAL")
