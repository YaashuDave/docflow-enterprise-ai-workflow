"""Read-only enterprise tools (pure Python, framework-free).

These functions are the single implementation of every tool. The MCP server exposes
them over the Model Context Protocol; tests call them directly. Keeping them free of
any agent-framework import is what lets Semantic Kernel, LangChain/LangGraph, Claude
Desktop or Copilot Studio all share the same tools through MCP.

All tools are READ-ONLY by design (least privilege): the agent gathers evidence; it can
never approve, pay or grant anything. State-changing actions are executed by the
deterministic workflow layer after the decision is made.
"""

from __future__ import annotations

import difflib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from docflow.config import DATA_DIR

_SUFFIXES = r"\b(inc|llc|ltd|limited|gmbh|co|corp|corporation|company|ab|kk|sas|pvt|plc|sa de cv|s a de c v|group)\b"


def normalize_name(name: str) -> str:
    n = name.lower().replace("&", " and ")
    n = re.sub(r"[^a-z0-9 ]+", " ", n)
    n = re.sub(_SUFFIXES, " ", n)
    return re.sub(r"\s+", " ", n).strip()


def normalize_code(value: str) -> str:
    """'AP Clerk' / 'ap-clerk' / 'AP_CLERK' -> 'AP_CLERK'."""
    return re.sub(r"[^A-Z0-9]+", "_", value.strip().upper()).strip("_")


SYSTEM_ALIASES = {
    "SAP": "SAP_FI", "SAP_FINANCE": "SAP_FI", "SAP_FINANCE_FI": "SAP_FI", "SAP_FI": "SAP_FI",
    "WORKDAY": "WORKDAY", "SALESFORCE": "SALESFORCE", "SFDC": "SALESFORCE",
    "AWS": "AWS_PROD", "AWS_PROD": "AWS_PROD", "AWS_PRODUCTION": "AWS_PROD", "AWS_PRODUCTION_ACCOUNT": "AWS_PROD",
    "GITHUB": "GITHUB", "GIT_HUB": "GITHUB",
}


class ReferenceStore:
    """In-memory facade over the synthetic systems of record (vendor master, HRIS, ...)."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.vendors = data["vendors"]
        self.employees = {e["employee_id"].upper(): e for e in data["employees"]}
        self.pos = {p["po_number"].upper(): p for p in data["purchase_orders"]}
        self.contracts = {c["contract_id"].upper(): c for c in data["contracts"]}
        self.budgets = {k.upper(): v for k, v in data["budgets"].items()}
        self.fx = data["fx_to_usd"]
        self.sanctions = data["sanctions"]
        self.systems = data["system_catalog"]
        self.paid = data["paid_invoices"]

    @classmethod
    def load(cls, path: Path | None = None) -> ReferenceStore:
        p = path or DATA_DIR / "reference.json"
        return cls(json.loads(p.read_text(encoding="utf-8")))

    # ------------------------------------------------------------------ helpers
    def find_vendor(self, name: str) -> tuple[dict[str, Any] | None, str, list[str]]:
        target = normalize_name(name)
        if not target:
            return None, "none", []
        for v in self.vendors:
            if v["name"].lower() == name.strip().lower():
                return v, "exact", []
        for v in self.vendors:
            if normalize_name(v["name"]) == target:
                return v, "normalized", []
        scored = sorted(((difflib.SequenceMatcher(None, target, normalize_name(v["name"])).ratio(), v)
                         for v in self.vendors), key=lambda t: -t[0])
        best_score, best = scored[0]
        if best_score >= 0.9:
            return best, "fuzzy", []
        return None, "none", [v["name"] for s, v in scored[:3] if s >= 0.6]


@lru_cache
def default_store() -> ReferenceStore:
    return ReferenceStore.load()


def _store(store: ReferenceStore | None) -> ReferenceStore:
    return store or default_store()


# ---------------------------------------------------------------------- tools


def lookup_vendor(name: str, store: ReferenceStore | None = None) -> dict[str, Any]:
    s = _store(store)
    v, how, candidates = s.find_vendor(name)
    if v is None:
        return {"found": False, "query": name, "similar_vendors": candidates}
    return {"found": True, "match_type": how, "vendor": {k: v[k] for k in
            ("vendor_id", "name", "status", "country", "currency", "tax_id", "bank_country")}}


def get_purchase_order(po_number: str, store: ReferenceStore | None = None) -> dict[str, Any]:
    s = _store(store)
    key = normalize_code(po_number).replace("PO_", "PO-")
    if not key.startswith("PO-") and key.isdigit():
        key = f"PO-{key}"
    po = s.pos.get(key)
    return {"found": po is not None, "po_number": po_number, "purchase_order": po}


def check_duplicate_invoice(vendor_name: str, invoice_number: str,
                            store: ReferenceStore | None = None) -> dict[str, Any]:
    s = _store(store)
    v, _, _ = s.find_vendor(vendor_name)
    norm = re.sub(r"[^A-Z0-9]", "", invoice_number.upper())
    if v is None:
        return {"duplicate": False, "vendor_resolved": False,
                "note": "Vendor not in vendor master; no ledger history to compare."}
    for p in s.paid:
        if p["vendor_id"] == v["vendor_id"] and re.sub(r"[^A-Z0-9]", "", p["invoice_number"].upper()) == norm:
            return {"duplicate": True, "vendor_resolved": True, "previous_payment": p}
    return {"duplicate": False, "vendor_resolved": True, "vendor_id": v["vendor_id"]}


def check_budget(cost_center: str, store: ReferenceStore | None = None) -> dict[str, Any]:
    s = _store(store)
    key = normalize_code(cost_center).replace("CC_", "CC-")
    b = s.budgets.get(key)
    return {"found": b is not None, "cost_center": cost_center, "budget": b}


def get_employee(employee_id: str, store: ReferenceStore | None = None) -> dict[str, Any]:
    s = _store(store)
    key = normalize_code(employee_id).replace("E_", "E-")
    e = s.employees.get(key)
    if e is None:
        return {"found": False, "employee_id": employee_id}
    mgr = s.employees.get((e["manager_id"] or "").upper())
    return {"found": True, "employee": {
        **{k: e[k] for k in ("employee_id", "name", "title", "department", "status", "employment_type",
                             "manager_id", "director_id", "cost_center")},
        "manager_name": mgr["name"] if mgr else None,
        "current_roles": e["roles"],
    }}


def convert_currency(amount: float, from_currency: str, to_currency: str = "USD",
                     store: ReferenceStore | None = None) -> dict[str, Any]:
    s = _store(store)
    f, t = from_currency.strip().upper(), to_currency.strip().upper()
    if f not in s.fx or t not in s.fx:
        return {"error": f"Unsupported currency pair {f}->{t}", "supported": sorted(s.fx)}
    rate = s.fx[f] / s.fx[t]
    return {"amount": amount, "from_currency": f, "to_currency": t, "rate": round(rate, 6),
            "converted_amount": round(amount * rate, 2), "rate_source": "Treasury reference rate FY2026"}


def screen_sanctions(entity_name: str, country: str | None = None,
                     store: ReferenceStore | None = None) -> dict[str, Any]:
    s = _store(store)
    target = normalize_name(entity_name)
    match = None
    for ent in s.sanctions["entities"]:
        en = normalize_name(ent["name"])
        if en == target or en in target or difflib.SequenceMatcher(None, en, target).ratio() >= 0.88:
            match = ent
            break
    high_risk = bool(country) and any(country.strip().lower() == c.lower()
                                      for c in s.sanctions["high_risk_countries"])
    return {"entity_name": entity_name, "sanctions_match": match is not None, "matched_entry": match,
            "country": country, "high_risk_jurisdiction": high_risk,
            "list_version": "Consolidated list 2026-06"}


def check_sod_conflict(employee_id: str, system: str, role: str,
                       store: ReferenceStore | None = None) -> dict[str, Any]:
    s = _store(store)
    sys_code = SYSTEM_ALIASES.get(normalize_code(system), normalize_code(system))
    cat = s.systems.get(sys_code)
    if cat is None:
        return {"system_found": False, "system": system, "known_systems": sorted(s.systems)}
    role_code = normalize_code(role)
    if role_code not in cat["roles"]:
        return {"system_found": True, "system": sys_code, "role_found": False, "role": role,
                "known_roles": sorted(cat["roles"])}
    emp = s.employees.get(normalize_code(employee_id).replace("E_", "E-"))
    held = emp["roles"].get(sys_code, []) if emp else []
    conflicts = sorted({b if a == role_code else a for a, b in cat["conflicts"]
                        if role_code in (a, b) and (b if a == role_code else a) in held})
    return {"system_found": True, "role_found": True, "system": sys_code, "role": role_code,
            "privileged": cat["roles"][role_code], "system_owner_id": cat["owner_id"],
            "current_roles_in_system": held, "sod_conflict": bool(conflicts), "conflicting_roles": conflicts}


def get_contract(contract_id: str, store: ReferenceStore | None = None) -> dict[str, Any]:
    s = _store(store)
    c = s.contracts.get(contract_id.strip().upper())
    return {"found": c is not None, "contract_id": contract_id, "contract": c}
