"""FastAPI service.

Why FastAPI: the whole stack is asyncio (Semantic Kernel, MCP client, OpenAI SDK), so an async
framework avoids thread-pool bridging; the Pydantic domain models double as request/response
schemas with validation and an auto-generated OpenAPI contract for integrators; it runs the same
under uvicorn locally and in Azure Container Apps / App Service.

Workflows run in the background (`202 Accepted` + polling) because an LLM pipeline takes seconds;
`?wait=true` is offered for interactive use. Human-in-the-loop: routed / held items are completed
by `POST /v1/workflows/{id}/review`. State lives in a durable store with an append-only audit trail
(`api/store.py`); identity and roles come from Entra ID tokens or API keys (`api/auth.py`). A minimal
reviewer console is served at `/ui`.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from docflow.api.auth import Authenticator, Principal, require
from docflow.api.store import Store, now_utc
from docflow.config import RUNS_DIR, Settings, get_settings
from docflow.domain.models import Action, WorkflowResult
from docflow.ingest.loaders import load_document_async
from docflow.pipeline.runtime import DocflowRuntime

MAX_DOC_CHARS = 50_000
STATIC_DIR = Path(__file__).parent / "static"
Status = Literal["queued", "running", "completed", "failed", "pending_review", "closed"]


class SubmitRequest(BaseModel):
    document: str = Field(min_length=1, max_length=MAX_DOC_CHARS)


class ReviewRequest(BaseModel):
    decision: Literal["accept", "override"]
    override_action: Action | None = None
    comment: str | None = Field(None, max_length=2000)


class ReviewRecord(ReviewRequest):
    reviewer: str  # taken from the authenticated principal, never from the request body
    reviewed_utc: str


class WorkflowRecord(BaseModel):
    id: str
    status: Status
    submitted_by: str
    submitted_utc: str
    source: str = "api"
    result: WorkflowResult | None = None
    review: ReviewRecord | None = None
    final_action: Action | None = None


RuntimeFactory = Callable[[], DocflowRuntime]


def create_app(runtime_factory: RuntimeFactory | None = None, settings: Settings | None = None,
               authenticator: Authenticator | None = None) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.store = Store(cfg.docflow_db_path)
        app.state.runtime = None
        app.state.startup_error = None
        app.state.tasks = set()
        try:
            rt = (runtime_factory or (lambda: DocflowRuntime(cfg)))()
            app.state.runtime = await rt.__aenter__()
        except Exception as e:  # start degraded: health endpoints still answer and explain why
            app.state.startup_error = f"{type(e).__name__}: {e}"
        if app.state.runtime is not None:  # at-least-once: resume work interrupted by a crash/redeploy
            for wid in app.state.store.interrupted():
                app.state.store.audit(wid, "system", "requeued_after_restart")
                schedule(WorkflowRecord(**app.state.store.get(wid)), app.state.store.document(wid) or "")
        yield
        for t in list(app.state.tasks):
            t.cancel()
        if app.state.runtime is not None:
            await app.state.runtime.__aexit__(None, None, None)
        app.state.store.close()

    app = FastAPI(title="Docflow - Enterprise Document-to-Action Agent", version="1.1.0", lifespan=lifespan)
    auth = authenticator or Authenticator(cfg)
    if cfg.docflow_otel:
        from docflow.observability import instrument_app

        instrument_app(app)

    def principal(request: Request) -> Principal:
        return auth.authenticate(request)

    def store() -> Store:
        return app.state.store

    def runtime() -> DocflowRuntime:
        if app.state.runtime is None:
            raise HTTPException(503, f"LLM runtime unavailable: {app.state.startup_error}")
        return app.state.runtime

    def save(rec: WorkflowRecord) -> None:
        store().update(rec.model_dump(mode="json"))

    def load(wid: str, who: Principal) -> WorkflowRecord:
        raw = store().get(wid)
        # submitters only see their own items; 404 (not 403) so ids of others' workflows are not disclosed
        if raw is None or (not who.has("reviewer") and raw["submitted_by"] != who.name):
            raise HTTPException(404, f"workflow {wid} not found")
        return WorkflowRecord(**raw)

    async def process(rec: WorkflowRecord, document: str) -> None:
        rec.status = "running"
        save(rec)
        res = await runtime().run(document, rec.id)
        rec.result = res
        action = res.recommendation.action if res.recommendation else Action.HOLD_FOR_REVIEW
        if res.error:
            rec.status = "failed"
        elif action in (Action.ROUTE_FOR_APPROVAL, Action.HOLD_FOR_REVIEW):
            rec.status = "pending_review"
        else:
            rec.status, rec.final_action = "completed", action
        save(rec)
        store().audit(rec.id, "docflow", "processed",
                      {"status": rec.status, "action": action.value,
                       "route_to": res.recommendation.route_to if res.recommendation else None,
                       "model": res.model, "error": res.error})

    def schedule(rec: WorkflowRecord, document: str) -> None:
        task = asyncio.create_task(process(rec, document))
        app.state.tasks.add(task)
        task.add_done_callback(app.state.tasks.discard)

    async def submit(document: str, wait: bool, who: Principal, source: str) -> WorkflowRecord:
        require(who, "submitter")
        runtime()
        rec = WorkflowRecord(id=f"wf_{uuid.uuid4().hex[:12]}", status="queued", submitted_by=who.name,
                             submitted_utc=now_utc(), source=source)
        store().create(rec.model_dump(mode="json"), document)
        store().audit(rec.id, who.name, "submitted", {"source": source, "chars": len(document)})
        if wait:
            await process(rec, document)
        else:
            schedule(rec, document)
        return rec

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse("/ui/")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> dict[str, Any]:
        rt = app.state.runtime
        if rt is None:
            raise HTTPException(503, f"not ready: {app.state.startup_error}")
        out: dict[str, Any] = {"status": "ready", "model": rt.model.label, "control_guard": rt.control_guard,
                               "auth_mode": auth.mode}
        if auth.mode == "none":
            out["warning"] = "authentication disabled (DOCFLOW_AUTH_MODE=none): development only"
        return out

    @app.get("/v1/me")
    async def me(who: Principal = Depends(principal)) -> dict[str, Any]:
        return {"name": who.name, "roles": sorted(who.roles), "auth_mode": auth.mode}

    @app.post("/v1/workflows", status_code=202, response_model=WorkflowRecord)
    async def create_workflow(body: SubmitRequest, wait: bool = Query(False),
                              who: Principal = Depends(principal)) -> WorkflowRecord:
        return await submit(body.document, wait, who, "api")

    @app.post("/v1/workflows/upload", status_code=202, response_model=WorkflowRecord)
    async def upload_workflow(file: UploadFile = File(...), wait: bool = Query(False),
                              who: Principal = Depends(principal)) -> WorkflowRecord:
        require(who, "submitter")
        data = await file.read()
        try:
            text = await load_document_async(file.filename or "upload.txt", data, cfg)
        except ValueError as e:
            raise HTTPException(415, str(e)) from e
        return await submit(text[:MAX_DOC_CHARS], wait, who, f"upload:{file.filename}")

    @app.get("/v1/workflows", response_model=list[WorkflowRecord])
    async def list_workflows(status: Status | None = None, limit: int = Query(100, ge=1, le=500),
                             who: Principal = Depends(principal)) -> list[WorkflowRecord]:
        mine = None if who.has("reviewer") else who.name
        return [WorkflowRecord(**r) for r in store().list(status, mine, limit)]

    @app.get("/v1/workflows/{wid}", response_model=WorkflowRecord)
    async def get_workflow(wid: str, who: Principal = Depends(principal)) -> WorkflowRecord:
        return load(wid, who)

    @app.get("/v1/workflows/{wid}/document")
    async def get_document(wid: str, who: Principal = Depends(principal)) -> dict[str, str]:
        load(wid, who)
        return {"id": wid, "document": store().document(wid) or ""}

    @app.get("/v1/workflows/{wid}/audit")
    async def get_audit(wid: str, who: Principal = Depends(principal)) -> list[dict[str, Any]]:
        require(who, "reviewer")
        load(wid, who)
        return store().events(wid)

    @app.post("/v1/workflows/{wid}/review", response_model=WorkflowRecord)
    async def review(wid: str, body: ReviewRequest, who: Principal = Depends(principal)) -> WorkflowRecord:
        require(who, "reviewer")
        rec = load(wid, who)
        if rec.status != "pending_review" or rec.result is None or rec.result.recommendation is None:
            raise HTTPException(409, f"workflow is {rec.status}; only pending_review items can be reviewed")
        if auth.mode != "none" and rec.submitted_by == who.name:
            raise HTTPException(403, "segregation of duties: you cannot review a workflow you submitted")
        if body.decision == "override" and body.override_action is None:
            raise HTTPException(422, "override_action is required for an override")
        if body.decision == "override" and not (body.comment or "").strip():
            raise HTTPException(422, "a comment is required to override the recommendation")
        rec.review = ReviewRecord(**body.model_dump(), reviewer=who.name, reviewed_utc=now_utc())
        rec.final_action = (body.override_action if body.decision == "override"
                            else rec.result.recommendation.action)
        rec.status = "closed"
        save(rec)
        store().audit(wid, who.name, f"review_{body.decision}",
                      {"recommended": rec.result.recommendation.action.value,
                       "final_action": rec.final_action.value if rec.final_action else None,
                       "comment": body.comment})
        return rec

    @app.get("/v1/tools")
    async def tools(who: Principal = Depends(principal)) -> list[dict[str, Any]]:
        rt = runtime()
        plugin = rt.kernel.get_plugin("enterprise")
        return [{"name": f.name, "description": f.description,
                 "parameters": [p.name for p in f.metadata.parameters]} for f in plugin.functions.values()]

    @app.get("/v1/evals")
    async def evals(who: Principal = Depends(principal)) -> list[dict[str, Any]]:
        out = []
        for d in sorted(RUNS_DIR.glob("*/summary.json")):
            s = json.loads(d.read_text(encoding="utf-8"))
            if "task_accuracy" not in s:  # e.g. real-document extraction runs have a different shape
                continue
            out.append({"run": s["meta"]["run"], "model": s["meta"]["model"], "n": s["n"],
                        "task_accuracy": s["task_accuracy"],
                        "tool_selection_accuracy": s["tool_selection_accuracy"],
                        "groundedness": s["groundedness"]})
        return out

    @app.get("/v1/evals/{run}")
    async def eval_run(run: str, who: Principal = Depends(principal)) -> dict[str, Any]:
        p = RUNS_DIR / run / "summary.json"
        if not p.resolve().is_relative_to(RUNS_DIR.resolve()) or not p.exists():
            raise HTTPException(404, "run not found")
        return json.loads(p.read_text(encoding="utf-8"))

    if STATIC_DIR.exists():
        app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")
    return app


def __getattr__(name: str) -> Any:  # `docflow.api.app:app` for uvicorn, built lazily from settings
    if name == "app":
        return create_app()
    raise AttributeError(name)
