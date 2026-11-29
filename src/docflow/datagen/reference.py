"""Deterministic synthetic enterprise reference data (the 'systems of record').

Everything here stands in for real enterprise systems the MCP tools would front:
vendor master (SAP), purchase orders, paid-invoice ledger, HRIS (Workday), budgets
(FP&A), contract register, sanctions screening service, SoD matrix (IAM), FX rates.
Company and vendor names are fictional.
"""

from __future__ import annotations

import random
from typing import Any

VENDOR_SEED = [
    # name, country, currency, status
    ("Fabrikam Industrial Supply Inc.", "United States", "USD", "ACTIVE"),
    ("Northwind Logistics LLC", "United States", "USD", "ACTIVE"),
    ("Adatum Analytics Ltd", "United Kingdom", "GBP", "ACTIVE"),
    ("Litware Software GmbH", "Germany", "EUR", "ACTIVE"),
    ("Tailspin Packaging Co.", "United States", "USD", "ACTIVE"),
    ("Proseware Inc.", "United States", "USD", "ACTIVE"),
    ("Wide World Importers", "United States", "USD", "ACTIVE"),
    ("Woodgrove Consulting Group", "United States", "USD", "ACTIVE"),
    ("Blue Yonder Freight Ltd", "United Kingdom", "GBP", "ACTIVE"),
    ("Coho Components Corp.", "United States", "USD", "ACTIVE"),
    ("Meridian Steel Works", "United States", "USD", "ACTIVE"),
    ("Harbor Point Electrical", "United States", "USD", "ACTIVE"),
    ("Summit Safety Gear LLC", "United States", "USD", "ACTIVE"),
    ("Keystone Calibration Services", "United States", "USD", "ACTIVE"),
    ("Bluewater Chemicals Inc.", "United States", "USD", "ACTIVE"),
    ("Cedar Ridge IT Services", "United States", "USD", "ACTIVE"),
    ("Ironclad Fasteners Inc.", "United States", "USD", "ACTIVE"),
    ("Pinnacle Office Supplies", "United States", "USD", "ACTIVE"),
    ("Silverline Cloud Hosting", "United States", "USD", "ACTIVE"),
    ("Granite Facility Services", "United States", "USD", "ACTIVE"),
    ("Lumen Print & Signage", "United States", "USD", "ACTIVE"),
    ("Orbit Telecom Solutions", "Canada", "CAD", "ACTIVE"),
    ("Vertex Machining GmbH", "Germany", "EUR", "ACTIVE"),
    ("Evergreen Waste Solutions", "United States", "USD", "ACTIVE"),
    ("Polaris Lab Supplies", "United States", "USD", "ACTIVE"),
    ("Redwood Staffing Partners", "United States", "USD", "ACTIVE"),
    ("Sterling Translation Services", "United Kingdom", "GBP", "ACTIVE"),
    ("Atlas Forklift Rental", "United States", "USD", "ACTIVE"),
    ("Quantum Sensors GmbH", "Germany", "EUR", "ACTIVE"),
    ("Nordic Bearings AB", "Sweden", "EUR", "ACTIVE"),
    ("Sakura Precision KK", "Japan", "JPY", "ACTIVE"),
    ("Maple Leaf Hydraulics Inc.", "Canada", "CAD", "ACTIVE"),
    ("Thames Engineering Ltd", "United Kingdom", "GBP", "ACTIVE"),
    ("Rhine Automation GmbH", "Germany", "EUR", "ACTIVE"),
    ("Brightpath Training Ltd", "United Kingdom", "GBP", "ACTIVE"),
    # non-active vendors drive AP-1 / PR-3 / CON-2 scenarios
    ("Contour Plastics LLC", "United States", "USD", "INACTIVE"),
    ("Gemini Freight Brokers", "United States", "USD", "INACTIVE"),
    ("Apex Valve & Fitting", "United States", "USD", "BLOCKED"),
    ("Halcyon Media Group", "United States", "USD", "BLOCKED"),
    ("Driftwood Catering Co.", "United States", "USD", "INACTIVE"),
]

DEPARTMENTS = {
    # dept: (cost center, annual budget, remaining budget)
    "Finance": ("CC-110", 900_000, 412_000),
    "Operations": ("CC-120", 2_400_000, 1_150_000),
    "Engineering": ("CC-130", 1_800_000, 760_000),
    "IT": ("CC-140", 1_500_000, 640_000),
    "Sales": ("CC-150", 700_000, 255_000),
    "HR": ("CC-160", 300_000, 3_200),  # nearly exhausted -> PR-2 / CON-3 rejections
    "Procurement": ("CC-170", 250_000, 96_000),
    "Facilities": ("CC-180", 600_000, 9_000),  # nearly exhausted
}

FIRST = ["Ava", "Liam", "Noah", "Mia", "Ethan", "Priya", "Arjun", "Sofia", "Lucas", "Chen", "Fatima",
         "Mateo", "Hana", "Omar", "Grace", "Ivan", "Leila", "Ravi", "Elena", "Kofi", "Zoe", "Diego",
         "Nina", "Samuel", "Aisha", "Tomas", "Yuki", "Marcus", "Ingrid", "Jonah"]
LAST = ["Patel", "Garcia", "Kim", "Okafor", "Nguyen", "Schmidt", "Rossi", "Haddad", "Silva", "Chen",
        "Novak", "Johansson", "Mensah", "Tanaka", "Murphy", "Kowalski", "Fischer", "Reyes", "Shah",
        "Andersen", "Dubois", "Moreau", "Ivanova", "Bauer", "Costa", "Lee", "Walsh", "Sato", "Grant", "Iyer"]

SYSTEMS: dict[str, dict[str, Any]] = {
    "SAP_FI": {
        "owner_dept": "Finance",
        "roles": {"AP_CLERK": False, "PAYMENT_APPROVER": False, "VENDOR_MASTER_EDIT": False,
                  "GL_ACCOUNTANT": False, "SAP_FI_ADMIN": True},
        "conflicts": [["AP_CLERK", "PAYMENT_APPROVER"], ["AP_CLERK", "VENDOR_MASTER_EDIT"],
                      ["PAYMENT_APPROVER", "VENDOR_MASTER_EDIT"]],
    },
    "WORKDAY": {
        "owner_dept": "HR",
        "roles": {"HR_VIEWER": False, "HR_PARTNER": False, "COMP_ANALYST": False, "PAYROLL_ADMIN": True},
        "conflicts": [["PAYROLL_ADMIN", "COMP_ANALYST"]],
    },
    "SALESFORCE": {
        "owner_dept": "Sales",
        "roles": {"SALES_USER": False, "SALES_MANAGER": False, "DISCOUNT_APPROVER": False, "SF_ADMIN": True},
        "conflicts": [["SALES_USER", "DISCOUNT_APPROVER"]],
    },
    "AWS_PROD": {
        "owner_dept": "IT",
        "roles": {"READ_ONLY": False, "DEVELOPER": False, "DEPLOYER": False, "DBA": True, "AWS_ADMIN": True},
        "conflicts": [["DEVELOPER", "DEPLOYER"]],
    },
    "GITHUB": {
        "owner_dept": "Engineering",
        "roles": {"MEMBER": False, "MAINTAINER": False, "RELEASE_MANAGER": False, "ORG_OWNER": True},
        "conflicts": [["MAINTAINER", "RELEASE_MANAGER"]],
    },
}

FX_TO_USD = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "CAD": 0.73, "JPY": 0.0067, "SEK": 0.095, "CHF": 1.13}

HIGH_RISK_COUNTRIES = ["Myanmar", "Belarus", "Venezuela", "Nicaragua"]

SANCTIONED_ENTITIES = [
    {"name": "Volkov Trading House", "country": "Cyprus"},
    {"name": "Red Sea Maritime Services", "country": "United Arab Emirates"},
    {"name": "Kestrel Dynamics FZE", "country": "United Arab Emirates"},
    {"name": "Arcadia Dual-Use Components", "country": "Turkey"},
    {"name": "Golden Crescent Exports", "country": "Malaysia"},
    {"name": "Borealis Shipping & Bunkering", "country": "Panama"},
]


def _tax_id(rng: random.Random, country: str) -> str:
    if country == "United States":
        return f"{rng.randint(10, 99)}-{rng.randint(1000000, 9999999)}"
    prefix = {"United Kingdom": "GB", "Germany": "DE", "Sweden": "SE", "Japan": "JP", "Canada": "CA"}.get(
        country, "XX")
    return f"{prefix}{rng.randint(100000000, 999999999)}"


def build_reference(seed: int = 7) -> dict[str, Any]:
    rng = random.Random(seed)

    vendors = []
    for i, (name, country, currency, status) in enumerate(VENDOR_SEED):
        vendors.append({
            "vendor_id": f"V-{1001 + i}",
            "name": name,
            "country": country,
            "currency": currency,
            "status": status,
            "tax_id": _tax_id(rng, country),
            "bank_country": country,
        })

    # ---- employees: CFO, a director per department, managers, staff, contractors
    employees: list[dict[str, Any]] = []
    used_names: set[str] = set()

    def new_name() -> str:
        while True:
            n = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
            if n not in used_names:
                used_names.add(n)
                return n

    eid = iter(range(1001, 2000))
    cfo = {"employee_id": "E-1000", "name": new_name(), "title": "Chief Financial Officer",
           "department": "Finance", "status": "ACTIVE", "employment_type": "EMPLOYEE",
           "manager_id": None, "director_id": None, "cost_center": "CC-110", "roles": {}}
    employees.append(cfo)
    directors: dict[str, str] = {}
    for dept, (cc, _, _) in DEPARTMENTS.items():
        d_id = f"E-{next(eid)}"
        directors[dept] = d_id
        employees.append({"employee_id": d_id, "name": new_name(), "title": f"Director, {dept}",
                          "department": dept, "status": "ACTIVE", "employment_type": "EMPLOYEE",
                          "manager_id": "E-1000", "director_id": "E-1000", "cost_center": cc, "roles": {}})
    for dept, (cc, _, _) in DEPARTMENTS.items():
        m_id = f"E-{next(eid)}"
        employees.append({"employee_id": m_id, "name": new_name(), "title": f"Manager, {dept}",
                          "department": dept, "status": "ACTIVE", "employment_type": "EMPLOYEE",
                          "manager_id": directors[dept], "director_id": directors[dept],
                          "cost_center": cc, "roles": {}})
        for k in range(5):
            e = {"employee_id": f"E-{next(eid)}", "name": new_name(),
                 "title": rng.choice(["Analyst", "Specialist", "Engineer", "Coordinator", "Associate"]),
                 "department": dept, "status": "ACTIVE",
                 "employment_type": "CONTRACTOR" if k == 4 else "EMPLOYEE",
                 "manager_id": m_id, "director_id": directors[dept], "cost_center": cc, "roles": {}}
            employees.append(e)
    # mark a few staff as terminated (IAM-1, PR-4, EXP-5 scenarios)
    staff = [e for e in employees if e["title"] in {"Analyst", "Specialist", "Engineer", "Coordinator", "Associate"}]
    for e in rng.sample(staff, 6):
        e["status"] = "TERMINATED"

    # existing role assignments (needed for SoD conflicts)
    active_staff = [e for e in staff if e["status"] == "ACTIVE"]
    for e in rng.sample(active_staff, 18):
        system = rng.choice(list(SYSTEMS))
        conflicts = SYSTEMS[system]["conflicts"]
        pair = rng.choice(conflicts)
        e["roles"].setdefault(system, []).append(pair[0])

    system_catalog = {
        s: {"owner_id": directors[cfg["owner_dept"]], "roles": cfg["roles"], "conflicts": cfg["conflicts"]}
        for s, cfg in SYSTEMS.items()
    }

    budgets = {cc: {"cost_center": cc, "department": dept, "annual_budget": ab, "remaining": rem,
                    "currency": "USD", "fiscal_year": "FY2026"}
               for dept, (cc, ab, rem) in DEPARTMENTS.items()}

    # ---- purchase orders
    active_vendors = [v for v in vendors if v["status"] == "ACTIVE"]
    pos = []
    for i in range(70):
        v = active_vendors[i % len(active_vendors)]
        amount = rng.choice([4_500, 8_000, 12_000, 18_500, 24_000, 32_000, 45_000, 60_000])
        consumed = rng.choice([0.0, 0.0, 0.25, 0.5])
        pos.append({
            "po_number": f"PO-{450100 + i}",
            "vendor_id": v["vendor_id"],
            "vendor_name": v["name"],
            "cost_center": rng.choice(list(budgets)),
            "amount": float(amount),
            "remaining": round(amount * (1 - consumed), 2),
            "currency": "USD",
            "status": "CLOSED" if i % 17 == 16 else "OPEN",
        })

    # ---- paid invoice ledger (duplicates are drawn from here)
    ledger = []
    for i in range(60):
        v = rng.choice(active_vendors)
        ledger.append({
            "vendor_id": v["vendor_id"],
            "vendor_name": v["name"],
            "invoice_number": f"{v['name'][:3].upper()}-{rng.randint(10000, 99999)}",
            "amount": float(rng.randint(300, 4_900) if i % 2 == 0 else rng.randint(5_000, 30_000)),
            "paid_date": f"2026-0{rng.randint(1, 5)}-{rng.randint(10, 28)}",
        })

    # ---- contract register
    contracts = []
    for i in range(len(vendors)):  # one contract per vendor, incl. inactive/blocked ones
        v = vendors[i]
        contracts.append({
            "contract_id": f"C-2023-{101 + i:03d}",
            "vendor_id": v["vendor_id"],
            "vendor_name": v["name"],
            "description": rng.choice(["Annual maintenance & support", "Managed services agreement",
                                       "Supply framework agreement", "SaaS subscription",
                                       "Facilities services contract", "Calibration services"]),
            "annual_value": float(rng.choice([18_000, 24_000, 36_000, 48_000, 60_000, 72_000, 85_000, 96_000])),
            "currency": "USD",
            "end_date": f"2026-{rng.randint(7, 12):02d}-{rng.randint(10, 28)}",
        })

    return {
        "vendors": vendors,
        "employees": employees,
        "system_catalog": system_catalog,
        "budgets": budgets,
        "purchase_orders": pos,
        "paid_invoices": ledger,
        "contracts": contracts,
        "fx_to_usd": FX_TO_USD,
        "sanctions": {"entities": SANCTIONED_ENTITIES, "high_risk_countries": HIGH_RISK_COUNTRIES},
    }
