"""API hardening: authentication modes, role checks, segregation of duties, audit trail, durability."""

from __future__ import annotations

import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from docflow.api.app import create_app
from docflow.api.auth import Authenticator, parse_api_keys
from docflow.config import Settings
from docflow.llm.scripted import scripted_chat_model
from docflow.pipeline.runtime import DocflowRuntime

KEYS = "k-alice=alice:submitter;k-bob=bob:reviewer;k-carol=carol:submitter|reviewer;k-root=root:admin"
ALICE, BOB, CAROL = {"x-api-key": "k-alice"}, {"x-api-key": "k-bob"}, {"x-api-key": "k-carol"}


def _routed(dataset: list[dict[str, Any]]) -> str:
    return next(w for w in dataset if w["gold"]["action"] == "ROUTE_FOR_APPROVAL" and not w["tags"])["document"]


@pytest.fixture
def keyed(gold_by_doc):
    s = Settings(_env_file=None, docflow_db_path=":memory:", docflow_auth_mode="api_key", docflow_api_keys=KEYS)
    with TestClient(create_app(lambda: DocflowRuntime(s, scripted_chat_model(gold_by_doc, s)), s)) as c:
        yield c


def test_api_key_parsing_rejects_unknown_roles() -> None:
    assert parse_api_keys("k=a:submitter|reviewer")["k"].roles == {"submitter", "reviewer"}
    with pytest.raises(ValueError):
        parse_api_keys("k=a:superuser")


def test_requests_without_valid_credentials_are_rejected(keyed) -> None:
    assert keyed.get("/v1/workflows").status_code == 401
    assert keyed.get("/v1/workflows", headers={"x-api-key": "wrong"}).status_code == 401
    assert keyed.get("/healthz").status_code == 200  # probes stay unauthenticated
    assert keyed.get("/readyz").json()["auth_mode"] == "api_key"


def test_roles_visibility_and_segregation_of_duties(keyed, dataset) -> None:
    doc = _routed(dataset)
    assert keyed.post("/v1/workflows?wait=true", json={"document": doc}, headers=BOB).status_code == 403
    wid = keyed.post("/v1/workflows?wait=true", json={"document": doc}, headers=CAROL).json()["id"]
    assert keyed.get(f"/v1/workflows/{wid}", headers=CAROL).json()["status"] == "pending_review"

    # a plain submitter cannot see someone else's workflow (404, id not disclosed) nor review
    assert keyed.get(f"/v1/workflows/{wid}", headers=ALICE).status_code == 404
    assert keyed.get("/v1/workflows", headers=ALICE).json() == []
    assert keyed.post(f"/v1/workflows/{wid}/review", json={"decision": "accept"}, headers=ALICE).status_code == 403
    # carol is a reviewer too, but submitted this one: segregation of duties
    r = keyed.post(f"/v1/workflows/{wid}/review", json={"decision": "accept"}, headers=CAROL)
    assert r.status_code == 403 and "segregation" in r.json()["detail"]
    # the reviewer's identity is the authenticated principal, not anything in the body
    ok = keyed.post(f"/v1/workflows/{wid}/review", json={"decision": "accept", "reviewer": "someone-else"},
                    headers=BOB).json()
    assert ok["status"] == "closed" and ok["review"]["reviewer"] == "bob"

    events = [e["event"] for e in keyed.get(f"/v1/workflows/{wid}/audit", headers=BOB).json()]
    assert events == ["submitted", "processed", "review_accept"]
    assert keyed.get(f"/v1/workflows/{wid}/audit", headers=ALICE).status_code == 403


def test_workflows_survive_restart_and_interrupted_work_is_requeued(gold_by_doc, dataset, tmp_path) -> None:
    s = Settings(_env_file=None, docflow_db_path=str(tmp_path / "docflow.db"))
    factory = lambda: DocflowRuntime(s, scripted_chat_model(gold_by_doc, s))  # noqa: E731
    doc = _routed(dataset)
    with TestClient(create_app(factory, s)) as c:
        done = c.post("/v1/workflows?wait=true", json={"document": doc}).json()["id"]
        # simulate a crash mid-flight: a record left in "running" with its document stored
        c.app.state.store.create({"id": "wf_crashed", "status": "running", "submitted_by": "dev",
                                  "submitted_utc": "2026-01-01T00:00:00+00:00", "source": "api"}, doc)
    with TestClient(create_app(factory, s)) as c:
        assert c.get(f"/v1/workflows/{done}").json()["status"] == "pending_review"
        for _ in range(100):
            if c.get("/v1/workflows/wf_crashed").json()["status"] == "pending_review":
                break
            time.sleep(0.1)
        assert c.get("/v1/workflows/wf_crashed").json()["status"] == "pending_review"
        assert [e["event"] for e in c.get("/v1/workflows/wf_crashed/audit").json()][:1] == ["requeued_after_restart"]


def test_entra_tokens_are_validated(monkeypatch) -> None:
    """Entra mode: signature, audience, issuer and expiry are all enforced; roles come from the token."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    s = Settings(_env_file=None, docflow_auth_mode="entra", entra_tenant_id="tid", entra_audience="api://docflow")
    auth = Authenticator(s)

    class FakeJWKS:
        def get_signing_key_from_jwt(self, token: str) -> Any:
            return type("K", (), {"key": key.public_key()})()

    auth.jwks = FakeJWKS()

    def token(**over: Any) -> str:
        claims = {"iss": "https://login.microsoftonline.com/tid/v2.0", "aud": "api://docflow",
                  "exp": int(time.time()) + 600, "preferred_username": "rev@contoso.com", "roles": ["reviewer"]}
        claims.update(over)
        return jwt.encode(claims, key, algorithm="RS256")

    def call(tok: str) -> Any:
        req = type("R", (), {"headers": {"authorization": f"Bearer {tok}"}})()
        return auth.authenticate(req)

    p = call(token())
    assert p.name == "rev@contoso.com" and p.has("reviewer") and not p.has("submitter")
    from fastapi import HTTPException

    for bad in (token(aud="api://other"), token(iss="https://evil/v2.0"), token(exp=int(time.time()) - 10),
                jwt.encode({"aud": "api://docflow"}, rsa.generate_private_key(public_exponent=65537,
                                                                              key_size=2048), algorithm="RS256")):
        with pytest.raises(HTTPException) as e:
            call(bad)
        assert e.value.status_code == 401
