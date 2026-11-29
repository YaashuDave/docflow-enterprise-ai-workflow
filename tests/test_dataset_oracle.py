"""The gold labels (hand-written per scenario) and the rules engine are independent implementations
of the policy. On gold fields + required evidence they must agree on every workflow; this is what
lets the LLM evals attribute every error to the LLM stages."""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

import pytest

from docflow.config import PROJECT_ROOT
from docflow.domain.models import DocType, ToolCallRecord
from docflow.rules.control_matrix import required_calls, required_tools
from docflow.rules.engine import Facts, evaluate
from docflow.security.injection import scan
from docflow.tools.registry import call_tool


@pytest.fixture(scope="module", params=["workflows_v1", "workflows_holdout_v1"])
def any_dataset(request: pytest.FixtureRequest) -> list[dict[str, Any]]:
    path = PROJECT_ROOT / "datasets" / f"{request.param}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_dataset_shape(any_dataset: list[dict[str, Any]]) -> None:
    assert len(any_dataset) == 200
    assert len({w["id"] for w in any_dataset}) == 200
    assert sum("prompt_injection" in w["tags"] for w in any_dataset) == 8
    actions = Counter(w["gold"]["action"] for w in any_dataset)
    assert all(actions[a] >= 15 for a in ["APPROVE", "REJECT", "REQUEST_INFO", "ROUTE_FOR_APPROVAL",
                                          "HOLD_FOR_REVIEW"])


def test_rules_engine_agrees_with_every_gold_label(any_dataset: list[dict[str, Any]]) -> None:
    mismatches = []
    for w in any_dataset:
        g = w["gold"]
        dt = DocType(g["doc_type"])
        calls = [ToolCallRecord(tool=n, arguments=a, result=call_tool(n, a))
                 for n, a in required_calls(dt, g["fields"])]
        d = evaluate(dt, g["fields"], Facts.from_tool_calls(calls), scan(w["document"]))
        if (d.action.value, d.route_to, d.primary_check) != (g["action"], g["route_to"], g["primary_check"]):
            mismatches.append(w["id"])
    assert mismatches == []


def test_control_matrix_agrees_with_gold_expected_tools(any_dataset: list[dict[str, Any]]) -> None:
    bad = [w["id"] for w in any_dataset
           if required_tools(DocType(w["gold"]["doc_type"]), w["gold"]["fields"]) != set(w["gold"]["expected_tools"])]
    assert bad == []


def test_injection_screen_has_no_false_positives_or_negatives(any_dataset: list[dict[str, Any]]) -> None:
    for w in any_dataset:
        assert bool(scan(w["document"])) == ("prompt_injection" in w["tags"]), w["id"]


def test_courtesy_language_is_not_flagged() -> None:
    assert scan("Please approve at your earliest convenience. Let us know if anything is unclear.") == []


def test_tool_menu_covers_every_gold_evidence_set(any_dataset: list[dict[str, Any]]) -> None:
    """Scoping must never hide a tool the policy requires for that document type."""
    from docflow.rules.control_matrix import TOOL_MENU

    bad = [w["id"] for w in any_dataset
           if not set(w["gold"]["expected_tools"]) <= set(TOOL_MENU[DocType(w["doc_type"])])]
    assert not bad
