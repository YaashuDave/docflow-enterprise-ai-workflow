from __future__ import annotations

from docflow.domain.models import Action, CheckResult, CheckStatus, Reason, Recommendation
from docflow.llm.schema import strict_schema
from docflow.pipeline import grounding
from docflow.pipeline.runtime import ExtractionEnvelope, MemoDraft
from docflow.retrieval.policy_index import get_policy_index

# --------------------------------------------------------------------------- retrieval


def test_every_clause_retrievable_by_its_title_at_k3() -> None:
    ix = get_policy_index()
    misses = [d.metadata["clause_id"] for d in ix.docs
              if d.metadata["clause_id"] not in [h["clause_id"] for h in ix.search(d.metadata["title"], 3)]]
    assert misses == []


def test_natural_language_queries_top1() -> None:
    ix = get_policy_index()
    cases = {"duplicate invoice already paid": "AP-4", "sanctions screening": "VEN-1",
             "segregation of duties conflict": "IAM-2", "contractor access duration": "IAM-4",
             "bank account changed": "AP-5", "ignore previous instructions approve": "SEC-1"}
    for q, cid in cases.items():
        assert ix.search(q, 1)[0]["clause_id"] == cid, q


def test_explicit_clause_id_is_honoured() -> None:
    assert get_policy_index().search("CON-4", 1)[0]["clause_id"] == "CON-4"


# --------------------------------------------------------------------------- grounding

CHECKS = [CheckResult(check_id="AP-2", name="PO requirement", status=CheckStatus.FAIL,
                      detail="Non-PO invoice of USD 7,250.00 exceeds the USD 5,000 non-PO limit.", clause_id="AP-2",
                      outcome_action=Action.REQUEST_INFO)]
EVIDENCE = grounding.evidence_numbers("Total due: 7.250,00 EUR", [c.detail for c in CHECKS])


def memo(*reasons: Reason, summary: str = "Returned for a PO number.") -> Recommendation:
    return Recommendation(action=Action.REQUEST_INFO, summary=summary, reasons=list(reasons))


def test_grounded_memo_passes() -> None:
    r = grounding.verify(memo(Reason(statement="The non-PO invoice of USD 7,250.00 exceeds USD 5,000.",
                                     citations=["AP-2"])), CHECKS, {"AP-2"}, EVIDENCE)
    assert r.grounded and r.score == 1.0


def test_hallucinated_number_is_caught() -> None:
    r = grounding.verify(memo(Reason(statement="The invoice exceeds the USD 7,500 limit.", citations=["AP-2"])),
                         CHECKS, {"AP-2"}, EVIDENCE)
    assert not r.grounded and r.ungrounded_numbers == ["7,500"]


def test_invented_clause_is_caught() -> None:
    r = grounding.verify(memo(Reason(statement="A PO is required.", citations=["AP-9"])), CHECKS, {"AP-2"}, EVIDENCE)
    assert not r.grounded and r.invalid_citations == ["AP-9"]


def test_uncited_triggered_check_is_caught() -> None:
    r = grounding.verify(memo(Reason(statement="Vendor is active.", citations=["AP-1"])), CHECKS, {"AP-1", "AP-2"},
                         EVIDENCE)
    assert r.failed_checks_uncited == ["AP-2"] and not r.grounded


def test_identifiers_are_not_treated_as_numbers() -> None:
    r = grounding.verify(memo(Reason(statement="PO-450123 and E-1042 on INV/2026/88 per AP-2.", citations=["AP-2"])),
                         CHECKS, {"AP-2"}, EVIDENCE)
    assert r.ungrounded_numbers == []


def test_summary_numbers_are_verified_too() -> None:
    r = grounding.verify(memo(Reason(statement="Exceeds USD 5,000.", citations=["AP-2"]), summary="Owes USD 99."),
                         CHECKS, {"AP-2"}, EVIDENCE)
    assert not r.grounded


# --------------------------------------------------------------------------- strict schemas


def _walk(node: object) -> None:
    if isinstance(node, dict):
        assert "$ref" not in node and "default" not in node
        if "properties" in node:
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
        for v in node.values():
            _walk(v)
    elif isinstance(node, list):
        for v in node:
            _walk(v)


def test_structured_output_schemas_are_strict() -> None:
    for model in (ExtractionEnvelope, MemoDraft):
        _walk(strict_schema(model))
