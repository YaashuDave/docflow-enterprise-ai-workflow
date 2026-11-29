from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from docflow.api.app import create_app
from docflow.evals.metrics import aggregate, field_equal, manual_touches
from docflow.llm.scripted import scripted_chat_model
from docflow.pipeline.runtime import DocflowRuntime


@pytest.fixture
def client(gold_by_doc, settings):
    app = create_app(lambda: DocflowRuntime(settings, scripted_chat_model(gold_by_doc, settings)), settings)
    with TestClient(app) as c:
        yield c


def _find(dataset: list[dict[str, Any]], action: str) -> dict[str, Any]:
    return next(w for w in dataset if w["gold"]["action"] == action and not w["tags"])


def test_health_and_ready(client) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json()["model"] == "scripted"


def test_straight_through_workflow_completes(client, dataset) -> None:
    w = _find(dataset, "APPROVE")
    r = client.post("/v1/workflows?wait=true", json={"document": w["document"]})
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "completed" and body["final_action"] == "APPROVE"
    assert client.get(f"/v1/workflows/{body['id']}").json()["result"]["tool_calls"]


def test_routed_workflow_needs_human_review(client, dataset) -> None:
    w = _find(dataset, "ROUTE_FOR_APPROVAL")
    wid = client.post("/v1/workflows?wait=true", json={"document": w["document"]}).json()["id"]
    assert client.get(f"/v1/workflows/{wid}").json()["status"] == "pending_review"
    bad = client.post(f"/v1/workflows/{wid}/review", json={"reviewer": "a.b", "decision": "override"})
    assert bad.status_code == 422
    no_reason = client.post(f"/v1/workflows/{wid}/review", json={"decision": "override", "override_action": "REJECT"})
    assert no_reason.status_code == 422  # overriding the recommendation requires a written reason
    ok = client.post(f"/v1/workflows/{wid}/review",
                     json={"decision": "override", "override_action": "REJECT", "comment": "duplicate request"})
    assert ok.json()["status"] == "closed" and ok.json()["final_action"] == "REJECT"
    assert client.post(f"/v1/workflows/{wid}/review", json={"reviewer": "a", "decision": "accept"}).status_code == 409


def test_upload_and_validation(client, dataset) -> None:
    w = _find(dataset, "REJECT")
    r = client.post("/v1/workflows/upload?wait=true", files={"file": ("doc.txt", w["document"].encode(), "text/plain")})
    assert r.json()["final_action"] == "REJECT"
    assert client.post("/v1/workflows/upload", files={"file": ("x.exe", b"MZ", "application/octet-stream")}
                       ).status_code == 415
    assert client.post("/v1/workflows", json={"document": ""}).status_code == 422
    assert client.get("/v1/workflows/nope").status_code == 404
    assert len(client.get("/v1/tools").json()) == 10


def test_degraded_start_reports_503(settings) -> None:
    def broken() -> DocflowRuntime:
        raise RuntimeError("no credentials")

    with TestClient(create_app(broken, settings)) as c:
        assert c.get("/healthz").status_code == 200
        assert c.get("/readyz").status_code == 503
        assert c.post("/v1/workflows", json={"document": "x"}).status_code == 503


def test_eval_endpoint_rejects_path_traversal(client) -> None:
    assert client.get("/v1/evals/..%2F..%2Fpyproject.toml").status_code == 404


# --------------------------------------------------------------------------- metrics


def test_field_equality_normalisation() -> None:
    assert field_equal("vendor_name", "NORTHWIND LOGISTICS", "Northwind Logistics LLC")
    assert field_equal("role", "AP Clerk", "AP_CLERK")
    assert field_equal("total", "1234.5", 1234.50)
    assert field_equal("tax_id", "pending", None)
    assert not field_equal("total", 1234.6, 1234.5)


def test_touch_model_penalises_errors() -> None:
    assert manual_touches("APPROVE", ["a", "b"], "APPROVE", True) == (4, 0)
    assert manual_touches("APPROVE", ["a", "b"], "REJECT", False) == (4, 5)
    assert manual_touches("HOLD_FOR_REVIEW", ["a"], "HOLD_FOR_REVIEW", True, conservative=True) == (3, 3)


def test_aggregate_tool_precision_recall() -> None:
    base = {"task_correct": True, "action_correct": True, "doc_type_correct": True, "fields": {"x": True},
            "arg_checks": [True], "duplicate_tool_calls": 0, "guard_backfilled": [], "grounded": True,
            "grounding_score": 1.0, "first_attempt_score": 1.0, "first_attempt_grounded": True, "citations": 1,
            "valid_citations": 1, "first_citations": 1, "first_valid_citations": 1, "memo_by": "llm",
            "primary_clause_cited": True, "critical_false_approval": False, "stp": True, "baseline_touches": 4,
            "system_touches": 0, "system_touches_conservative": 0, "latency_ms": 10.0, "llm_calls": 3, "usage": {},
            "error": None, "tags": [], "doc_type": "invoice", "gold_action": "APPROVE", "pred_action": "APPROVE"}
    s1 = {**base, "expected_tools": ["a", "b"], "agent_tools": ["a", "b"], "tool_exact": True}
    s2 = {**base, "expected_tools": ["a", "b"], "agent_tools": ["a", "c"], "tool_exact": False}
    agg = aggregate([s1, s2])
    assert agg["tool_selection_accuracy"] == 0.5
    assert agg["tool_precision"] == 0.75 and agg["tool_recall"] == 0.75


def test_foundry_project_endpoint_normalised_to_resource_root() -> None:
    from docflow.config import Settings

    s = Settings(azure_openai_endpoint="https://res.services.ai.azure.com/api/projects/my-proj/")
    assert s.azure_openai_endpoint == "https://res.services.ai.azure.com"
    assert Settings(azure_openai_endpoint="https://res.openai.azure.com/").azure_openai_endpoint == \
        "https://res.openai.azure.com"


def test_reviewer_console_is_served(client) -> None:
    r = client.get("/ui/")
    assert r.status_code == 200 and "Docflow" in r.text
    assert client.get("/", follow_redirects=False).headers["location"] == "/ui/"
