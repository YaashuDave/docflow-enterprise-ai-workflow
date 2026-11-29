"""Typed domain model shared by every layer (pipeline, MCP tools, API, evals).

Keeping one Pydantic model set is deliberate: FastAPI uses it for request/response
validation, the LLM extraction stage uses it to emit JSON Schema for constrained
decoding, and the eval harness uses it to diff predictions against gold labels.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class DocType(StrEnum):
    INVOICE = "invoice"
    PURCHASE_REQUEST = "purchase_request"
    EXPENSE_REPORT = "expense_report"
    VENDOR_ONBOARDING = "vendor_onboarding"
    ACCESS_REQUEST = "access_request"
    CONTRACT_RENEWAL = "contract_renewal"


class Action(StrEnum):
    APPROVE = "APPROVE"  # straight-through, no human touch
    REJECT = "REJECT"  # straight-through, auto-returned with reasons
    REQUEST_INFO = "REQUEST_INFO"  # straight-through, auto-returned to submitter
    ROUTE_FOR_APPROVAL = "ROUTE_FOR_APPROVAL"  # policy-mandated human approver
    HOLD_FOR_REVIEW = "HOLD_FOR_REVIEW"  # specialist review (risk / data problem)


#: Actions the system can complete without an internal human touch.
STRAIGHT_THROUGH_ACTIONS = frozenset({Action.APPROVE, Action.REJECT, Action.REQUEST_INFO})


class CheckStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    MISSING_EVIDENCE = "MISSING_EVIDENCE"  # a required tool was not called / returned nothing
    NOT_APPLICABLE = "NOT_APPLICABLE"


# --------------------------------------------------------------------------- fields
# Every field is Optional: the extractor must be allowed to say "not in document"
# instead of being forced to invent a value (a major hallucination source).


class InvoiceFields(BaseModel):
    vendor_name: str | None = Field(None, description="Legal or trading name of the vendor issuing the invoice")
    invoice_number: str | None = Field(None, description="Invoice identifier exactly as printed")
    invoice_date: str | None = Field(None, description="Invoice date as YYYY-MM-DD")
    po_number: str | None = Field(None, description="Purchase order number referenced (e.g. PO-450123), null if none")
    currency: str | None = Field(None, description="ISO 4217 code, e.g. USD, EUR")
    subtotal: float | None = None
    tax: float | None = None
    total: float | None = Field(None, description="Total amount due")
    bank_details_changed: bool = Field(
        False, description="True only if the document announces new or changed remittance/bank details"
    )


class PurchaseRequestFields(BaseModel):
    requester_employee_id: str | None = Field(None, description="Employee ID of the requester, e.g. E-1042")
    cost_center: str | None = Field(None, description="Cost center code, e.g. CC-120")
    vendor_name: str | None = None
    item_description: str | None = None
    amount: float | None = Field(None, description="Total requested amount in the stated currency")
    currency: str | None = Field(None, description="ISO 4217 code")


ExpenseCategory = Literal["meals", "lodging", "transport", "airfare", "alcohol", "other"]


class ExpenseLine(BaseModel):
    date: str | None = Field(None, description="YYYY-MM-DD")
    category: ExpenseCategory = "other"
    description: str | None = None
    amount: float | None = None
    receipt_attached: bool = True


class ExpenseReportFields(BaseModel):
    employee_id: str | None = None
    submission_date: str | None = Field(None, description="Date the report was submitted, YYYY-MM-DD")
    currency: str | None = None
    lines: list[ExpenseLine] = Field(default_factory=list)
    total: float | None = None


class VendorOnboardingFields(BaseModel):
    legal_name: str | None = None
    country: str | None = Field(None, description="Country of registration (full English name)")
    tax_id: str | None = Field(None, description="Tax / VAT / EIN identifier, null if not provided")
    bank_country: str | None = Field(None, description="Country where the vendor's bank account is held")
    contact_email: str | None = None
    services_description: str | None = None


class AccessRequestFields(BaseModel):
    employee_id: str | None = Field(None, description="Employee ID of the person who needs access")
    system: str | None = Field(None, description="System code, e.g. SAP_FI, WORKDAY, SALESFORCE, AWS_PROD, GITHUB")
    role: str | None = Field(None, description="Role code requested, e.g. AP_CLERK")
    duration_days: int | None = Field(None, description="Requested access duration in days, null if permanent")
    justification: str | None = None


class ContractRenewalFields(BaseModel):
    contract_id: str | None = Field(None, description="Contract identifier, e.g. C-2023-014")
    vendor_name: str | None = None
    current_annual_value: float | None = None
    proposed_annual_value: float | None = None
    currency: str | None = None
    term_months: int | None = None
    cost_center: str | None = None


FIELD_MODELS: dict[DocType, type[BaseModel]] = {
    DocType.INVOICE: InvoiceFields,
    DocType.PURCHASE_REQUEST: PurchaseRequestFields,
    DocType.EXPENSE_REPORT: ExpenseReportFields,
    DocType.VENDOR_ONBOARDING: VendorOnboardingFields,
    DocType.ACCESS_REQUEST: AccessRequestFields,
    DocType.CONTRACT_RENEWAL: ContractRenewalFields,
}


# --------------------------------------------------------------------------- pipeline outputs


class ToolCallRecord(BaseModel):
    """One tool invocation captured by the Semantic Kernel function-invocation filter."""

    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    result: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    source: Literal["agent", "guard"] = "agent"  # "guard" = deterministic control backfill


class CheckResult(BaseModel):
    check_id: str  # e.g. "AP-4"
    name: str
    status: CheckStatus
    detail: str
    clause_id: str  # policy clause that mandates the check (citation anchor)
    outcome_action: Action | None = None  # action this check forces when it fails


class Citation(BaseModel):
    kind: Literal["policy", "document", "tool"]
    ref: str  # clause id, quoted doc span, or tool name


class Reason(BaseModel):
    statement: str
    citations: list[str] = Field(default_factory=list, description="Policy clause ids, e.g. ['AP-4']")


class Recommendation(BaseModel):
    action: Action
    route_to: str | None = None
    summary: str
    reasons: list[Reason] = Field(default_factory=list)
    generated_by: Literal["llm", "template"] = "llm"


class GroundingReport(BaseModel):
    statements: int = 0
    supported_statements: int = 0
    citations: int = 0
    valid_citations: int = 0
    ungrounded_numbers: list[str] = Field(default_factory=list)
    invalid_citations: list[str] = Field(default_factory=list)
    failed_checks_uncited: list[str] = Field(default_factory=list)

    @property
    def score(self) -> float:
        return self.supported_statements / self.statements if self.statements else 0.0

    @property
    def grounded(self) -> bool:
        return (
            self.statements > 0
            and self.supported_statements == self.statements
            and not self.failed_checks_uncited
        )


class StageTiming(BaseModel):
    stage: str
    ms: float


class WorkflowResult(BaseModel):
    workflow_id: str
    doc_type: DocType | None
    fields: dict[str, Any] = Field(default_factory=dict)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    checks: list[CheckResult] = Field(default_factory=list)
    recommendation: Recommendation | None = None
    grounding: GroundingReport | None = None  # final memo (after retry / template fallback)
    first_attempt_grounding: GroundingReport | None = None  # raw LLM, before any repair
    recommendation_attempts: int = 0
    usage: dict[str, int] = Field(default_factory=dict)
    model: str | None = None
    security_flags: list[str] = Field(default_factory=list)
    guard_backfilled_tools: list[str] = Field(default_factory=list)
    agent_transcript: list[dict[str, Any]] = Field(default_factory=list)  # agent turns (text + tool calls)
    timings: list[StageTiming] = Field(default_factory=list)
    llm_calls: int = 0
    error: str | None = None
