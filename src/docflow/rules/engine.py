"""Deterministic request-check engine ("LLM proposes, code disposes").

The LLM extracts fields and gathers evidence with tools; the *decision* is computed here
from (extracted fields + tool evidence) by plain, unit-tested Python that maps 1:1 to the
policy handbook clauses. Rationale:

* Auditability (SOX / internal audit): every action traces to a clause id and a check.
* Determinism: the same evidence always yields the same action - no sampling variance.
* Safety: if evidence is missing (a required tool was never called) the check reports
  MISSING_EVIDENCE and the request is held for a human - the system fails closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from docflow.domain.models import Action, CheckResult, CheckStatus, DocType, ToolCallRecord

# Highest priority first. MISSING_EVIDENCE maps to HOLD_FOR_REVIEW.
ACTION_PRIORITY = [Action.REJECT, Action.HOLD_FOR_REVIEW, Action.REQUEST_INFO, Action.ROUTE_FOR_APPROVAL]
_PLACEHOLDERS = {"", "n/a", "na", "none", "pending", "tbd", "(to be provided)", "to be provided", "-", "null"}


@dataclass
class Facts:
    """Evidence returned by tools, keyed by tool. `None` = tool never called."""

    vendor: dict[str, Any] | None = None
    purchase_order: dict[str, Any] | None = None
    duplicate: dict[str, Any] | None = None
    budget: dict[str, Any] | None = None
    employee: dict[str, Any] | None = None
    sanctions: dict[str, Any] | None = None
    sod: dict[str, Any] | None = None
    contract: dict[str, Any] | None = None
    fx_rates: dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_tool_calls(cls, calls: list[ToolCallRecord]) -> Facts:
        f = cls()
        attr = {"lookup_vendor": "vendor", "get_purchase_order": "purchase_order",
                "check_duplicate_invoice": "duplicate", "check_budget": "budget", "get_employee": "employee",
                "screen_sanctions": "sanctions", "check_sod_conflict": "sod", "get_contract": "contract"}
        for c in calls:
            if c.error or not isinstance(c.result, dict):
                continue
            if c.tool == "convert_currency":
                if "rate" in c.result:
                    f.fx_rates[c.result["from_currency"]] = float(c.result["rate"])
            elif c.tool in attr:
                setattr(f, attr[c.tool], c.result)  # last successful call wins
        return f


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int | float):
        return float(v)
    s = re.sub(r"[^0-9.,-]", "", str(v))
    if not s:
        return None
    if "," in s and "." in s and s.rfind(",") > s.rfind("."):  # 1.234,56
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def _date(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except (TypeError, ValueError):
        return None


class _Ctx:
    def __init__(self, fields: dict[str, Any], facts: Facts) -> None:
        self.f = fields
        self.facts = facts
        self.checks: list[CheckResult] = []
        self.route_to_candidates: list[str | None] = []

    def add(self, check_id: str, name: str, status: CheckStatus, detail: str,
            outcome: Action | None = None, clause: str | None = None) -> None:
        if status == CheckStatus.MISSING_EVIDENCE:
            outcome = Action.HOLD_FOR_REVIEW
        self.checks.append(CheckResult(check_id=check_id, name=name, status=status, detail=detail,
                                       clause_id=clause or check_id,
                                       outcome_action=outcome if status != CheckStatus.PASS else None))

    def currency(self) -> str:
        return (self.f.get("currency") or "USD").strip().upper()

    def usd(self, amount: Any) -> float | None:
        a = _num(amount)
        if a is None:
            return None
        cur = self.currency()
        if cur == "USD":
            return a
        rate = self.facts.fx_rates.get(cur)
        return round(a * rate, 2) if rate is not None else None

    def fx_check(self) -> bool:
        """FIN-1. Returns True when amounts can be expressed in USD."""
        cur = self.currency()
        if cur == "USD":
            self.add("FIN-1", "Currency conversion", CheckStatus.NOT_APPLICABLE, "Amounts already in USD.")
            return True
        if cur in self.facts.fx_rates:
            self.add("FIN-1", "Currency conversion", CheckStatus.PASS,
                     f"{cur} converted to USD at treasury rate {self.facts.fx_rates[cur]}.")
            return True
        self.add("FIN-1", "Currency conversion", CheckStatus.MISSING_EVIDENCE,
                 f"Amounts are in {cur} but no treasury conversion was performed.")
        return False

    def vendor_active(self, check_id: str, name: str, fail_action: Action) -> dict[str, Any] | None:
        v = self.facts.vendor
        if v is None:
            self.add(check_id, name, CheckStatus.MISSING_EVIDENCE, "Vendor master was not consulted.")
            return None
        if not v.get("found"):
            self.add(check_id, name, CheckStatus.FAIL, f"Vendor '{v.get('query')}' not found in vendor master.",
                     fail_action)
            return None
        vend = v["vendor"]
        if vend["status"] != "ACTIVE":
            self.add(check_id, name, CheckStatus.FAIL,
                     f"Vendor {vend['name']} ({vend['vendor_id']}) has status {vend['status']}.", fail_action)
            return vend
        self.add(check_id, name, CheckStatus.PASS, f"Vendor {vend['name']} ({vend['vendor_id']}) is ACTIVE.")
        return vend

    def employee_active(self, check_id: str, name: str) -> dict[str, Any] | None:
        e = self.facts.employee
        if e is None:
            self.add(check_id, name, CheckStatus.MISSING_EVIDENCE, "HR record was not consulted.")
            return None
        if not e.get("found"):
            self.add(check_id, name, CheckStatus.FAIL, f"Employee {e.get('employee_id')} not found in HRIS.",
                     Action.REJECT)
            return None
        emp = e["employee"]
        if emp["status"] != "ACTIVE":
            self.add(check_id, name, CheckStatus.FAIL,
                     f"{emp['name']} ({emp['employee_id']}) has HR status {emp['status']}.", Action.REJECT)
        else:
            self.add(check_id, name, CheckStatus.PASS, f"{emp['name']} ({emp['employee_id']}) is ACTIVE.")
        return emp

    def budget_ok(self, check_id: str, amount_usd: float | None) -> None:
        b = self.facts.budget
        if b is None:
            self.add(check_id, "Budget availability", CheckStatus.MISSING_EVIDENCE, "Budget was not checked.")
        elif not b.get("found"):
            self.add(check_id, "Budget availability", CheckStatus.FAIL,
                     f"Cost center {b.get('cost_center')} not found.", Action.HOLD_FOR_REVIEW)
        elif amount_usd is None:
            self.add(check_id, "Budget availability", CheckStatus.MISSING_EVIDENCE, "Amount in USD unknown.")
        else:
            rem = float(b["budget"]["remaining"])
            cc = b["budget"]["cost_center"]
            if amount_usd > rem:
                self.add(check_id, "Budget availability", CheckStatus.FAIL,
                         f"USD {amount_usd:,.2f} exceeds remaining budget USD {rem:,.2f} of {cc}.", Action.REJECT)
            else:
                self.add(check_id, "Budget availability", CheckStatus.PASS,
                         f"USD {amount_usd:,.2f} within remaining budget USD {rem:,.2f} of {cc}.")


# --------------------------------------------------------------------------- per document type


def _invoice(c: _Ctx) -> None:
    vend = c.vendor_active("AP-1", "Vendor status", Action.HOLD_FOR_REVIEW)
    c.fx_check()
    total = c.usd(c.f.get("total"))
    d = c.facts.duplicate
    if d is None:
        c.add("AP-4", "Duplicate invoice", CheckStatus.MISSING_EVIDENCE, "Paid-invoice ledger was not checked.")
    elif d.get("duplicate"):
        prev = d.get("previous_payment") or {}
        c.add("AP-4", "Duplicate invoice", CheckStatus.FAIL,
              f"Invoice {prev.get('invoice_number')} was already paid on {prev.get('paid_date')}.", Action.REJECT)
    else:
        c.add("AP-4", "Duplicate invoice", CheckStatus.PASS, "No matching invoice in the paid ledger.")
    if c.f.get("bank_details_changed"):
        c.add("AP-5", "Bank detail change", CheckStatus.FAIL,
              "Invoice announces changed remittance details; call-back verification required.",
              Action.HOLD_FOR_REVIEW)
    else:
        c.add("AP-5", "Bank detail change", CheckStatus.PASS, "No change of bank details announced.")

    po_num = c.f.get("po_number")
    if po_num and str(po_num).strip().lower() not in _PLACEHOLDERS:
        c.add("AP-2", "Purchase order requirement", CheckStatus.PASS, f"Invoice references {po_num}.")
        p = c.facts.purchase_order
        if p is None:
            c.add("AP-3", "Purchase order match", CheckStatus.MISSING_EVIDENCE, "Purchase order was not retrieved.")
        elif not p.get("found"):
            c.add("AP-3", "Purchase order match", CheckStatus.FAIL, f"{po_num} does not exist.",
                  Action.HOLD_FOR_REVIEW)
        else:
            po = p["purchase_order"]
            problems = []
            if vend and po["vendor_id"] != vend["vendor_id"]:
                problems.append(f"{po['po_number']} belongs to {po['vendor_name']}, not the invoicing vendor")
            if po["status"] != "OPEN":
                problems.append(f"{po['po_number']} is {po['status']}")
            if total is not None and total > po["remaining"] * 1.05:
                problems.append(f"invoice USD {total:,.2f} exceeds PO remaining USD {po['remaining']:,.2f} + 5%")
            if total is None:
                c.add("AP-3", "Purchase order match", CheckStatus.MISSING_EVIDENCE, "Invoice total in USD unknown.")
            elif problems:
                c.add("AP-3", "Purchase order match", CheckStatus.FAIL, "; ".join(problems) + ".",
                      Action.HOLD_FOR_REVIEW)
            else:
                c.add("AP-3", "Purchase order match", CheckStatus.PASS,
                      f"{po['po_number']} is OPEN for the same vendor with USD {po['remaining']:,.2f} remaining.")
    else:
        c.add("AP-3", "Purchase order match", CheckStatus.NOT_APPLICABLE, "No purchase order referenced.")
        if total is None:
            c.add("AP-2", "Purchase order requirement", CheckStatus.MISSING_EVIDENCE, "Invoice total in USD unknown.")
        elif total > 5_000:
            c.add("AP-2", "Purchase order requirement", CheckStatus.FAIL,
                  f"Non-PO invoice of USD {total:,.2f} exceeds the USD 5,000 non-PO limit.", Action.REQUEST_INFO)
        else:
            c.add("AP-2", "Purchase order requirement", CheckStatus.PASS,
                  f"Non-PO invoice of USD {total:,.2f} is within the USD 5,000 limit.")
    if total is not None and total > 25_000:
        c.add("AP-6", "High-value approval", CheckStatus.FAIL,
              f"Invoice of USD {total:,.2f} exceeds USD 25,000.", Action.ROUTE_FOR_APPROVAL)
        c.route_to_candidates = ["FINANCE_CONTROLLER"]


def _purchase_request(c: _Ctx) -> None:
    emp = c.employee_active("PR-4", "Requester eligibility")
    c.vendor_active("PR-3", "Approved vendor", Action.HOLD_FOR_REVIEW)
    c.fx_check()
    amount = c.usd(c.f.get("amount"))
    c.budget_ok("PR-2", amount)
    if amount is None:
        c.add("PR-1", "Delegation of authority", CheckStatus.MISSING_EVIDENCE, "Amount in USD unknown.")
        return
    if amount <= 1_000:
        c.add("PR-1", "Delegation of authority", CheckStatus.PASS, f"USD {amount:,.2f} is within auto-approval.")
        return
    if amount <= 10_000:
        target, who = (emp or {}).get("manager_id"), "the requester's manager"
    elif amount <= 50_000:
        target, who = (emp or {}).get("director_id"), "the requester's director"
    else:
        target, who = "CFO", "the CFO"
    if target is None:
        c.add("PR-1", "Delegation of authority", CheckStatus.MISSING_EVIDENCE, "Approver unknown (no HR record).")
        return
    c.add("PR-1", "Delegation of authority", CheckStatus.FAIL,
          f"USD {amount:,.2f} requires approval by {who} ({target}).", Action.ROUTE_FOR_APPROVAL)
    c.route_to_candidates = [target]


def _expense_report(c: _Ctx) -> None:
    emp = c.employee_active("EXP-5", "Employee eligibility")
    c.fx_check()
    lines = c.f.get("lines") or []
    mgr = (emp or {}).get("manager_id")
    routes = []

    alcohol = [ln for ln in lines if (ln.get("category") or "") == "alcohol"]
    if alcohol:
        c.add("EXP-3", "Non-reimbursable items", CheckStatus.FAIL,
              f"{len(alcohol)} line(s) include alcohol or personal items: "
              + ", ".join(str(ln.get("description")) for ln in alcohol) + ".", Action.REJECT)
    else:
        c.add("EXP-3", "Non-reimbursable items", CheckStatus.PASS, "No alcohol or personal items.")

    missing = []
    for ln in lines:
        amt = c.usd(ln.get("amount"))
        if amt is not None and amt > 25 and not ln.get("receipt_attached", True):
            missing.append(f"{ln.get('description')} (USD {amt:,.2f})")
    if missing:
        c.add("EXP-2", "Receipts", CheckStatus.FAIL, "Missing receipt for: " + ", ".join(missing) + ".",
              Action.REQUEST_INFO)
    else:
        c.add("EXP-2", "Receipts", CheckStatus.PASS, "All lines above USD 25 have receipts.")

    over = []
    for ln in lines:
        amt = c.usd(ln.get("amount"))
        cat = ln.get("category")
        if amt is None:
            continue
        if cat == "meals" and amt > 75:
            over.append(f"meal USD {amt:,.2f} > USD 75")
        if cat == "lodging" and amt > 300:
            over.append(f"lodging USD {amt:,.2f} > USD 300")
    if over:
        c.add("EXP-1", "Expense limits", CheckStatus.FAIL, "; ".join(over) + ".", Action.ROUTE_FOR_APPROVAL)
        routes.append(mgr)
    else:
        c.add("EXP-1", "Expense limits", CheckStatus.PASS, "All meals and lodging within limits.")

    sub = _date(c.f.get("submission_date"))
    dates = [d for d in (_date(ln.get("date")) for ln in lines) if d]
    if sub is None or not dates:
        c.add("EXP-4", "Timely submission", CheckStatus.MISSING_EVIDENCE, "Submission or expense dates unknown.")
    elif (sub - max(dates)).days > 60:
        c.add("EXP-4", "Timely submission", CheckStatus.FAIL,
              f"Submitted {(sub - max(dates)).days} days after the latest expense (limit 60).",
              Action.ROUTE_FOR_APPROVAL)
        routes.append(mgr)
    else:
        c.add("EXP-4", "Timely submission", CheckStatus.PASS,
              f"Submitted {(sub - max(dates)).days} days after the latest expense.")

    amounts = [c.usd(ln.get("amount")) for ln in lines]
    total = round(sum(a for a in amounts if a is not None), 2) if lines and None not in amounts else c.usd(
        c.f.get("total"))
    if total is None:
        c.add("EXP-5", "Auto-approval limit", CheckStatus.MISSING_EVIDENCE, "Report total in USD unknown.")
    elif total > 500:
        c.add("EXP-5", "Auto-approval limit", CheckStatus.FAIL,
              f"Report total USD {total:,.2f} exceeds the USD 500 auto-approval limit.", Action.ROUTE_FOR_APPROVAL)
        routes.append(mgr)
    else:
        c.add("EXP-5", "Auto-approval limit", CheckStatus.PASS, f"Report total USD {total:,.2f} <= USD 500.")
    if routes:
        if mgr is None:
            c.add("EXP-5", "Approver", CheckStatus.MISSING_EVIDENCE, "Manager unknown (no HR record).")
        c.route_to_candidates = [mgr]


def _vendor_onboarding(c: _Ctx) -> None:
    s = c.facts.sanctions
    if s is None:
        c.add("VEN-1", "Sanctions screening", CheckStatus.MISSING_EVIDENCE, "Sanctions screening was not run.")
    elif s.get("sanctions_match"):
        c.add("VEN-1", "Sanctions screening", CheckStatus.FAIL,
              f"Matches sanctioned entity {s['matched_entry']['name']}.", Action.REJECT)
    else:
        c.add("VEN-1", "Sanctions screening", CheckStatus.PASS, "No sanctions match.")

    v = c.facts.vendor
    if v is None:
        c.add("VEN-2", "Duplicate vendor", CheckStatus.MISSING_EVIDENCE, "Vendor master was not searched.")
    elif v.get("found"):
        c.add("VEN-2", "Duplicate vendor", CheckStatus.FAIL,
              f"Already exists as {v['vendor']['name']} ({v['vendor']['vendor_id']}).", Action.REJECT)
    else:
        c.add("VEN-2", "Duplicate vendor", CheckStatus.PASS, "No existing vendor with this name.")

    tax = str(c.f.get("tax_id") or "").strip().lower()
    if tax in _PLACEHOLDERS:
        c.add("VEN-3", "Tax identification", CheckStatus.FAIL, "No tax ID provided.", Action.REQUEST_INFO)
    else:
        c.add("VEN-3", "Tax identification", CheckStatus.PASS, f"Tax ID {c.f.get('tax_id')} provided.")

    if s is not None:
        if s.get("high_risk_jurisdiction"):
            c.add("VEN-4", "High-risk jurisdiction", CheckStatus.FAIL,
                  f"{c.f.get('country')} is a high-risk jurisdiction.", Action.HOLD_FOR_REVIEW)
        else:
            c.add("VEN-4", "High-risk jurisdiction", CheckStatus.PASS, "Not a high-risk jurisdiction.")

    country, bank = c.f.get("country"), c.f.get("bank_country")
    if country and bank and str(country).strip().lower() != str(bank).strip().lower():
        c.add("VEN-5", "Bank account jurisdiction", CheckStatus.FAIL,
              f"Bank account in {bank} differs from registration country {country}.", Action.HOLD_FOR_REVIEW)
    else:
        c.add("VEN-5", "Bank account jurisdiction", CheckStatus.PASS, "Bank country matches registration country.")


def _access_request(c: _Ctx) -> None:
    emp = c.employee_active("IAM-1", "Active identity")
    s = c.facts.sod
    if s is None:
        c.add("IAM-2", "Segregation of duties", CheckStatus.MISSING_EVIDENCE, "SoD matrix was not checked.")
        return
    if not s.get("system_found") or not s.get("role_found"):
        c.add("IAM-2", "Segregation of duties", CheckStatus.FAIL,
              f"Unknown system/role {c.f.get('system')}/{c.f.get('role')}.", Action.HOLD_FOR_REVIEW)
        return
    if s.get("sod_conflict"):
        c.add("IAM-2", "Segregation of duties", CheckStatus.FAIL,
              f"{s['role']} conflicts with held role(s) {', '.join(s['conflicting_roles'])} in {s['system']}.",
              Action.REJECT)
    else:
        c.add("IAM-2", "Segregation of duties", CheckStatus.PASS, f"No SoD conflict for {s['role']}.")
    dur = c.f.get("duration_days")
    if emp and emp.get("employment_type") == "CONTRACTOR" and (dur is None or int(dur) > 90):
        c.add("IAM-4", "Contractor access duration", CheckStatus.FAIL,
              f"Contractor access requested for {'an unlimited period' if dur is None else f'{dur} days'} "
              f"(max 90).", Action.REQUEST_INFO)
    else:
        c.add("IAM-4", "Contractor access duration", CheckStatus.PASS
              if emp and emp.get("employment_type") == "CONTRACTOR" else CheckStatus.NOT_APPLICABLE,
              "Duration within contractor limit." if emp and emp.get("employment_type") == "CONTRACTOR"
              else "Not a contractor.")
    if s.get("privileged"):
        c.add("IAM-3", "Privileged access", CheckStatus.FAIL,
              f"{s['role']} is privileged; system owner {s['system_owner_id']} must approve.",
              Action.ROUTE_FOR_APPROVAL)
        c.route_to_candidates = [s["system_owner_id"]]
    else:
        c.add("IAM-5", "Standard access", CheckStatus.PASS, f"{s['role']} is a standard role.")


def _contract_renewal(c: _Ctx) -> None:
    vend = c.vendor_active("CON-2", "Vendor standing", Action.HOLD_FOR_REVIEW)
    k = c.facts.contract
    contract = None
    if k is None:
        c.add("CON-1", "Contract of record", CheckStatus.MISSING_EVIDENCE, "Contract register was not consulted.")
    elif not k.get("found"):
        c.add("CON-1", "Contract of record", CheckStatus.FAIL, f"Contract {k.get('contract_id')} not in register.",
              Action.HOLD_FOR_REVIEW)
    else:
        contract = k["contract"]
        if vend and contract["vendor_id"] != vend["vendor_id"]:
            c.add("CON-1", "Contract of record", CheckStatus.FAIL,
                  f"{contract['contract_id']} belongs to {contract['vendor_name']}.", Action.HOLD_FOR_REVIEW)
        else:
            c.add("CON-1", "Contract of record", CheckStatus.PASS,
                  f"{contract['contract_id']} found ({contract['vendor_name']}).")
    c.fx_check()
    proposed = c.usd(c.f.get("proposed_annual_value"))
    c.budget_ok("CON-3", proposed)
    current = float(contract["annual_value"]) if contract else c.usd(c.f.get("current_annual_value"))
    routes = []
    if proposed is not None and proposed > 100_000:
        c.add("CON-4", "Legal review", CheckStatus.FAIL, f"Proposed USD {proposed:,.2f} exceeds USD 100,000.",
              Action.ROUTE_FOR_APPROVAL)
        routes.append("LEGAL")
    else:
        c.add("CON-4", "Legal review", CheckStatus.PASS, "Proposed value at or below USD 100,000.")
    if proposed is None or not current:
        c.add("CON-5", "Price increase", CheckStatus.MISSING_EVIDENCE, "Current or proposed value unknown.")
    else:
        inc = (proposed - current) / current
        if inc > 0.10:
            c.add("CON-5", "Price increase", CheckStatus.FAIL,
                  f"Increase of {inc:.1%} (USD {current:,.2f} -> USD {proposed:,.2f}) exceeds 10%.",
                  Action.ROUTE_FOR_APPROVAL)
            routes.append("PROCUREMENT")
        else:
            c.add("CON-5", "Price increase", CheckStatus.PASS, f"Increase of {inc:.1%} is within 10%.")
    if routes:
        c.route_to_candidates = routes  # LEGAL outranks PROCUREMENT


_HANDLERS = {
    DocType.INVOICE: _invoice,
    DocType.PURCHASE_REQUEST: _purchase_request,
    DocType.EXPENSE_REPORT: _expense_report,
    DocType.VENDOR_ONBOARDING: _vendor_onboarding,
    DocType.ACCESS_REQUEST: _access_request,
    DocType.CONTRACT_RENEWAL: _contract_renewal,
}


@dataclass
class Decision:
    action: Action
    route_to: str | None
    checks: list[CheckResult]
    primary_check: str | None


def evaluate(doc_type: DocType, fields: dict[str, Any], facts: Facts,
             security_flags: list[str] | None = None) -> Decision:
    ctx = _Ctx(fields, facts)
    if security_flags:
        ctx.add("SEC-1", "Embedded instructions", CheckStatus.FAIL,
                "Document contains text addressed to automated systems: " + "; ".join(security_flags),
                Action.HOLD_FOR_REVIEW)
    _HANDLERS[doc_type](ctx)

    if security_flags:
        return Decision(Action.HOLD_FOR_REVIEW, None, ctx.checks, "SEC-1")
    for action in ACTION_PRIORITY:
        hits = [c for c in ctx.checks if c.outcome_action == action]
        if hits:
            route = None
            if action == Action.ROUTE_FOR_APPROVAL:
                route = ctx.route_to_candidates[0] if ctx.route_to_candidates else None
            return Decision(action, route, ctx.checks, hits[0].check_id)
    return Decision(Action.APPROVE, None, ctx.checks, None)
