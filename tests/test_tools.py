from docflow.tools import impl


def test_vendor_lookup_exact_normalized_fuzzy_and_missing() -> None:
    assert impl.lookup_vendor("Northwind Logistics LLC")["vendor"]["vendor_id"] == "V-1002"
    assert impl.lookup_vendor("NORTHWIND LOGISTICS")["match_type"] == "normalized"
    assert impl.lookup_vendor("Northwnd Logistics")["match_type"] == "fuzzy"
    miss = impl.lookup_vendor("Totally Unknown Widgets")
    assert miss["found"] is False


def test_vendor_status_is_reported() -> None:
    assert impl.lookup_vendor("Apex Valve & Fitting")["vendor"]["status"] == "BLOCKED"


def test_duplicate_invoice_detects_paid_invoice_with_formatting_noise() -> None:
    paid = impl.default_store().paid[0]
    hit = impl.check_duplicate_invoice(paid["vendor_name"], paid["invoice_number"].lower())
    assert hit["duplicate"] is True
    assert impl.check_duplicate_invoice(paid["vendor_name"], "NEVER-SEEN-1")["duplicate"] is False


def test_purchase_order_lookup_accepts_bare_number() -> None:
    assert impl.get_purchase_order("PO-450100")["found"]
    assert impl.get_purchase_order("450100")["found"]
    assert not impl.get_purchase_order("PO-999999")["found"]


def test_currency_conversion() -> None:
    r = impl.convert_currency(100, "eur")
    assert r["converted_amount"] == 108.0 and r["rate"] == 1.08
    assert "error" in impl.convert_currency(1, "XYZ")


def test_sanctions_and_high_risk() -> None:
    hit = impl.screen_sanctions("Volkov Trading House Ltd", "Cyprus")
    assert hit["sanctions_match"] is True
    clean = impl.screen_sanctions("Aurora Robotics Inc.", "Myanmar")
    assert clean["sanctions_match"] is False and clean["high_risk_jurisdiction"] is True


def test_sod_conflict_privileged_and_aliases() -> None:
    store = impl.default_store()
    emp = next(e for e in store.employees.values() if e["roles"].get("SAP_FI") == ["AP_CLERK"])
    r = impl.check_sod_conflict(emp["employee_id"], "SAP FI", "Payment Approver")
    assert r["sod_conflict"] is True and r["conflicting_roles"] == ["AP_CLERK"]
    p = impl.check_sod_conflict("E-1020", "AWS production account", "dba")
    assert p["privileged"] is True and p["system_owner_id"].startswith("E-")
    assert impl.check_sod_conflict("E-1020", "Mainframe", "X")["system_found"] is False


def test_employee_record_includes_manager() -> None:
    e = impl.get_employee("e-1020")["employee"]
    assert e["manager_id"] and e["manager_name"]
