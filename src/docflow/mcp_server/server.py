"""Enterprise systems-of-record exposed as an MCP server (official `mcp` SDK, FastMCP).

Why MCP rather than framework-native tools:
* One tool implementation serves every client: the Semantic Kernel agent (MCPStdioPlugin),
  the LangGraph comparison agent (langchain-mcp-adapters), Claude Desktop / VS Code /
  Copilot Studio - no per-framework re-wrapping.
* Process isolation: the tool server owns the system-of-record credentials; the agent
  process never sees them. It can be deployed, scaled and audited independently
  (stdio for local/eval, streamable HTTP behind the API gateway in production).
* Tool contracts (JSON Schema, read-only annotations) are explicit and versionable.

Tool descriptions are written as *when-to-use* guidance because, for the model, the
description is the tool-selection policy.
"""

from __future__ import annotations

import argparse
import os
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from docflow.tools import registry

mcp = FastMCP(
    "contoso-enterprise-tools",
    log_level="WARNING",
    instructions="Read-only access to Contoso's vendor master, purchase orders, paid-invoice ledger, HR records, "
                 "budgets, contract register, sanctions screening, SoD matrix, FX rates and the policy handbook.",
)
RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


@mcp.tool(annotations=RO)
def search_policy(query: str, top_k: int = 4) -> dict[str, Any]:
    """Search the Finance & Operations control handbook. Use for EVERY document to retrieve the policy
    clauses (with clause ids such as AP-4, PR-1) that govern the request, so the recommendation can cite them."""
    return registry.search_policy(query, top_k)


@mcp.tool(annotations=RO)
def lookup_vendor(name: str) -> dict[str, Any]:
    """Look up a company in the vendor master (status ACTIVE/INACTIVE/BLOCKED, vendor id, country).
    Use for invoices, purchase requests and contract renewals to verify the vendor, and for vendor
    onboarding to detect a duplicate of an existing vendor. The vendor master is the only source of a
    vendor's status: call it even when another tool (e.g. get_contract) already returned the vendor's name."""
    return registry.call_tool("lookup_vendor", {"name": name})


@mcp.tool(annotations=RO)
def get_purchase_order(po_number: str) -> dict[str, Any]:
    """Retrieve a purchase order (vendor, status, remaining amount). Use ONLY when an invoice references
    a PO number; do not call it for invoices without a PO."""
    return registry.call_tool("get_purchase_order", {"po_number": po_number})


@mcp.tool(annotations=RO)
def check_duplicate_invoice(vendor_name: str, invoice_number: str) -> dict[str, Any]:
    """Check the paid-invoice ledger for an invoice with the same vendor and invoice number.
    Use for every vendor invoice."""
    return registry.call_tool("check_duplicate_invoice",
                              {"vendor_name": vendor_name, "invoice_number": invoice_number})


@mcp.tool(annotations=RO)
def check_budget(cost_center: str) -> dict[str, Any]:
    """Get the remaining FY budget of a cost center (e.g. CC-120). Use for purchase requests and
    contract renewals."""
    return registry.call_tool("check_budget", {"cost_center": cost_center})


@mcp.tool(annotations=RO)
def get_employee(employee_id: str) -> dict[str, Any]:
    """Get an employee's HR record: status (ACTIVE/TERMINATED), employment type (EMPLOYEE/CONTRACTOR),
    manager and director ids, current system roles. Use for purchase requests (requester),
    expense reports (claimant) and access requests (person receiving access)."""
    return registry.call_tool("get_employee", {"employee_id": employee_id})


@mcp.tool(annotations=RO)
def convert_currency(amount: float, from_currency: str, to_currency: str = "USD") -> dict[str, Any]:
    """Convert an amount to USD at the treasury reference rate. Use ONLY when the document's
    currency is not USD (policy thresholds are in USD). Do not call it for USD documents."""
    return registry.call_tool("convert_currency",
                              {"amount": amount, "from_currency": from_currency, "to_currency": to_currency})


@mcp.tool(annotations=RO)
def screen_sanctions(entity_name: str, country: str | None = None) -> dict[str, Any]:
    """Screen a company against the consolidated sanctions list and flag high-risk jurisdictions.
    Use for vendor onboarding requests."""
    return registry.call_tool("screen_sanctions", {"entity_name": entity_name, "country": country})


@mcp.tool(annotations=RO)
def check_sod_conflict(employee_id: str, system: str, role: str) -> dict[str, Any]:
    """Check a requested system role against the segregation-of-duties matrix and the person's current
    roles; also says whether the role is privileged and who owns the system. Use for access requests."""
    return registry.call_tool("check_sod_conflict", {"employee_id": employee_id, "system": system, "role": role})


@mcp.tool(annotations=RO)
def get_contract(contract_id: str) -> dict[str, Any]:
    """Retrieve a contract from the contract register (vendor, current annual value). Use for contract
    renewals. It does not say whether the vendor is still approved: also call lookup_vendor."""
    return registry.call_tool("get_contract", {"contract_id": contract_id})


def main() -> None:
    parser = argparse.ArgumentParser(description="Contoso enterprise MCP tool server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    # Warm-up: build the policy index before accepting requests so the first call is not a cold start.
    registry.search_policy("warm up", top_k=1)
    if args.transport == "streamable-http":
        mcp.settings.host, mcp.settings.port = args.host, args.port
        # Keep DNS-rebinding protection ON; explicitly allow the service names callers use (e.g. "mcp:8765").
        hosts = [h.strip() for h in os.environ.get("DOCFLOW_MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
        hosts += [f"127.0.0.1:{args.port}", f"localhost:{args.port}"]
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=[])
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
