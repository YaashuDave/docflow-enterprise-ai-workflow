"""Document-to-action pipeline on Semantic Kernel + MCP.

Stages (each timed and recorded in the WorkflowResult trace):

  0. security screen      deterministic prompt-injection scan            (SEC-1)
  1. classify + extract   LLM, strict JSON-schema structured output      (Semantic Kernel)
  2. investigate          SK ChatCompletionAgent calling MCP tools       (Semantic Kernel + MCP)
  3. control guard        backfill mandatory tool calls the agent missed (control matrix, via MCP)
  4. request checks       deterministic rules engine -> action/route     (pure Python)
  5. recommend            LLM memo with clause citations                 (Semantic Kernel)
  6. verify grounding     deterministic verifier; 1 repair attempt; template fallback

Why Semantic Kernel is the orchestration layer: first-party Azure OpenAI/Foundry connectors
with Entra ID auth, a stable v1 API, native MCP plugins, and *filters* - the
function-invocation filter below is the single choke point where every tool call is
audited (name, args, result, latency). The same hook is where allow-lists, PII redaction
or human approval for write-tools would be enforced in production.
"""

from __future__ import annotations

import contextvars
import json
import sys
import time
from collections.abc import Iterator
from contextlib import AsyncExitStack, contextmanager
from typing import Any

from opentelemetry import trace
from pydantic import BaseModel
from semantic_kernel import Kernel
from semantic_kernel.agents import ChatCompletionAgent
from semantic_kernel.connectors.ai import FunctionChoiceBehavior
from semantic_kernel.connectors.mcp import MCPStdioPlugin, MCPStreamableHttpPlugin
from semantic_kernel.contents import ChatHistory, FunctionCallContent, FunctionResultContent
from semantic_kernel.filters import FilterTypes, FunctionInvocationContext
from semantic_kernel.functions import KernelArguments

from docflow.config import Settings, get_settings
from docflow.domain.models import (
    FIELD_MODELS,
    AccessRequestFields,
    Action,
    CheckStatus,
    ContractRenewalFields,
    DocType,
    ExpenseReportFields,
    InvoiceFields,
    PurchaseRequestFields,
    Reason,
    Recommendation,
    StageTiming,
    ToolCallRecord,
    VendorOnboardingFields,
    WorkflowResult,
)
from docflow.llm import prompts
from docflow.llm.factory import ChatModel, Usage, build_chat_model
from docflow.llm.schema import response_format
from docflow.pipeline import grounding
from docflow.retrieval.policy_index import get_policy_index
from docflow.rules.control_matrix import TOOL_MENU, required_calls
from docflow.rules.engine import Facts, evaluate
from docflow.security.injection import scan

MCP_PLUGIN = "enterprise"
_TRACER = trace.get_tracer("docflow.pipeline")  # no-op unless a tracer provider is configured

# Per-workflow capture of tool calls. Context variables keep concurrent workflows that share
# one kernel + one MCP session isolated from each other.
_CALLS: contextvars.ContextVar[list[ToolCallRecord] | None] = contextvars.ContextVar("calls", default=None)
_SOURCE: contextvars.ContextVar[str] = contextvars.ContextVar("source", default="agent")


class ExtractionEnvelope(BaseModel):
    doc_type: DocType
    invoice: InvoiceFields | None
    purchase_request: PurchaseRequestFields | None
    expense_report: ExpenseReportFields | None
    vendor_onboarding: VendorOnboardingFields | None
    access_request: AccessRequestFields | None
    contract_renewal: ContractRenewalFields | None


class MemoDraft(BaseModel):
    summary: str
    reasons: list[Reason]


def _to_json(value: Any) -> Any:
    if isinstance(value, list):
        value = "".join(getattr(v, "text", str(v)) for v in value)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


async def _audit_filter(context: FunctionInvocationContext, next: Any) -> None:
    """SK function-invocation filter: records every MCP tool call for the trace and the evals."""
    calls = _CALLS.get()
    start = time.perf_counter()
    err = None
    try:
        await next(context)
    except Exception as e:  # tool failure must not crash the workflow; it becomes missing evidence
        err = f"{type(e).__name__}: {e}"
        raise
    finally:
        if calls is not None and context.function.plugin_name == MCP_PLUGIN:
            params = {p.name for p in context.function.metadata.parameters}
            args = {k: v for k, v in context.arguments.items() if k in params}
            result = _to_json(context.result.value) if context.result is not None else None
            calls.append(ToolCallRecord(tool=context.function.name, arguments=args, result=result, error=err,
                                        duration_ms=round((time.perf_counter() - start) * 1000, 1),
                                        source=_SOURCE.get()))  # type: ignore[arg-type]


class DocflowRuntime:
    """Long-lived runtime: one chat model, one kernel, one MCP session, many workflows."""

    def __init__(self, settings: Settings | None = None, chat_model: ChatModel | None = None,
                 control_guard: bool | None = None) -> None:
        self.settings = settings or get_settings()
        self.model = chat_model or build_chat_model(self.settings)
        self.control_guard = self.settings.docflow_control_guard if control_guard is None else control_guard
        self.kernel = Kernel()
        self.kernel.add_service(self.model.service)
        self.kernel.add_filter(FilterTypes.FUNCTION_INVOCATION, _audit_filter)
        self._stack = AsyncExitStack()
        self.mcp: MCPStdioPlugin | MCPStreamableHttpPlugin | None = None
        self.agent: ChatCompletionAgent | None = None
        self.policy = get_policy_index()

    async def __aenter__(self) -> DocflowRuntime:
        if self.settings.docflow_mcp_url:  # production: separately deployed tool server
            self.mcp = MCPStreamableHttpPlugin(name=MCP_PLUGIN, url=self.settings.docflow_mcp_url,
                                               description="Contoso enterprise systems of record",
                                               load_prompts=False, request_timeout=60)
        else:  # local / eval: tool server as a child process over stdio
            self.mcp = MCPStdioPlugin(name=MCP_PLUGIN, description="Contoso enterprise systems of record",
                                      command=sys.executable, args=["-m", "docflow.mcp_server"],
                                      load_prompts=False, request_timeout=60)
        await self._stack.enter_async_context(self.mcp)
        self.kernel.add_plugin(self.mcp)
        settings = self.model.execution_settings(tools=True, max_tokens=4000)
        settings.function_choice_behavior.maximum_auto_invoke_attempts = self.settings.docflow_max_agent_turns
        self.agent = ChatCompletionAgent(name="EvidenceAgent", instructions=prompts.AGENT_INSTRUCTIONS,
                                         kernel=self.kernel, service=self.model.service,
                                         arguments=KernelArguments(settings=settings))
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._stack.aclose()

    # ------------------------------------------------------------------ public API
    async def run(self, document: str, workflow_id: str = "adhoc") -> WorkflowResult:
        res = WorkflowResult(workflow_id=workflow_id, doc_type=None, model=self.model.label)
        usage = Usage()
        calls: list[ToolCallRecord] = []
        token = _CALLS.set(calls)
        span = _TRACER.start_span("docflow.workflow", attributes={"docflow.workflow_id": workflow_id,
                                                                  "gen_ai.request.model": self.model.label})
        try:
            with trace.use_span(span, end_on_exit=False):
                await self._run(document, res, usage, calls)
        except Exception as e:  # fail closed: any pipeline failure is a human review
            span.record_exception(e)
            span.set_status(trace.StatusCode.ERROR, type(e).__name__)
            res.error = f"{type(e).__name__}: {e}"
            res.recommendation = Recommendation(action=Action.HOLD_FOR_REVIEW, summary=(
                "Automated processing failed; routed to a specialist for manual review."), generated_by="template")
        finally:
            _CALLS.reset(token)
            res.tool_calls = list(calls)
            res.llm_calls = usage.calls
            res.usage = {"prompt_tokens": usage.prompt_tokens, "cached_tokens": usage.cached_tokens,
                         "completion_tokens": usage.completion_tokens, "reasoning_tokens": usage.reasoning_tokens}
            # Metadata only - never document text or field values (PII) in telemetry.
            rec = res.recommendation
            span.set_attributes({
                "docflow.doc_type": res.doc_type.value if res.doc_type else "unknown",
                "docflow.action": rec.action.value if rec else "none",
                "docflow.route_to": (rec.route_to or "") if rec else "",
                "docflow.memo_generated_by": rec.generated_by if rec else "none",
                "docflow.guard_backfilled": len(res.guard_backfilled_tools),
                "docflow.tool_calls": len(res.tool_calls),
                "docflow.security_flags": len(res.security_flags),
                "docflow.error": bool(res.error),
                "gen_ai.usage.input_tokens": usage.prompt_tokens,
                "gen_ai.usage.output_tokens": usage.completion_tokens,
                "docflow.llm_calls": usage.calls,
            })
            span.end()
        return res

    # ------------------------------------------------------------------ stages
    async def _run(self, document: str, res: WorkflowResult, usage: Usage, calls: list[ToolCallRecord]) -> None:
        @contextmanager
        def stage(name: str) -> Iterator[None]:
            """Times a stage into the trace record and emits an OpenTelemetry span for it."""
            t0 = time.perf_counter()
            with _TRACER.start_as_current_span(f"docflow.{name}"):
                try:
                    yield
                finally:
                    res.timings.append(StageTiming(stage=name, ms=round((time.perf_counter() - t0) * 1000, 1)))

        with stage("security_screen"):
            res.security_flags = scan(document)

        with stage("extract"):
            doc_type, fields = await self.extract(document, usage)
            res.doc_type, res.fields = doc_type, fields

        with stage("investigate"):
            res.agent_transcript = await self.investigate(document, doc_type, fields, usage)

        if self.control_guard:
            with stage("control_guard"):
                res.guard_backfilled_tools = await self.backfill(doc_type, fields, calls)

        with stage("rules"):
            decision = evaluate(doc_type, fields, Facts.from_tool_calls(calls), res.security_flags)
            res.checks = decision.checks

        with stage("recommend"):
            await self.recommend(document, res, decision.action, decision.route_to, calls, usage)

    async def extract(self, document: str, usage: Usage) -> tuple[DocType, dict[str, Any]]:
        history = ChatHistory(system_message=prompts.EXTRACTION_SYSTEM)
        history.add_user_message(prompts.EXTRACTION_USER.format(document=document))
        settings = self.model.execution_settings(response_format=response_format(ExtractionEnvelope),
                                                 max_tokens=8000)
        last_err: Exception | None = None
        for _ in range(2):
            msg = await self.model.service.get_chat_message_content(history, settings, kernel=self.kernel)
            usage.add_message(msg)
            try:
                env = ExtractionEnvelope.model_validate_json(str(msg))
            except Exception as e:  # malformed output (rare with strict schemas) -> one retry
                last_err = e
                continue
            fields_obj = getattr(env, env.doc_type.value)
            if fields_obj is None:
                fields_obj = FIELD_MODELS[env.doc_type]()
            return env.doc_type, fields_obj.model_dump()
        raise RuntimeError(f"Extraction failed: {last_err}")

    async def investigate(self, document: str, doc_type: DocType, fields: dict[str, Any],
                          usage: Usage) -> list[dict[str, Any]]:
        assert self.agent is not None
        task = prompts.AGENT_TASK.format(doc_type=doc_type.value, fields=json.dumps(fields, indent=1),
                                         document=document)
        transcript: list[dict[str, Any]] = []

        def record(message: Any) -> None:
            calls = [i.name for i in message.items if isinstance(i, FunctionCallContent)]
            results = [i.name for i in message.items if isinstance(i, FunctionResultContent)]
            transcript.append({"role": str(message.role), "text": (message.content or "")[:600],
                               "tool_calls": calls, "tool_results": results,
                               "recovered": bool((message.metadata or {}).get("tool_call_recovery"))})

        async def on_intermediate(message: Any) -> None:
            usage.add_message(message)
            record(message)

        token = _SOURCE.set("agent")
        try:
            thread = None
            async for item in self.agent.invoke(messages=task, on_intermediate_message=on_intermediate,
                                                arguments=self._scoped_arguments(doc_type)):
                usage.add_message(item.message)
                record(item.message)
                thread = item.thread
            if thread is not None:
                await thread.delete()
        finally:
            _SOURCE.reset(token)
        return transcript

    def _scoped_arguments(self, doc_type: DocType) -> KernelArguments | None:
        """Least-privilege tool exposure (DOCFLOW_TOOL_SCOPING): advertise only this doc type's tool menu."""
        if not self.settings.docflow_tool_scoping:
            return None
        settings = self.model.execution_settings(tools=True, max_tokens=4000)
        settings.function_choice_behavior = FunctionChoiceBehavior.Auto(
            filters={"included_functions": [f"{MCP_PLUGIN}-{t}" for t in TOOL_MENU[doc_type]]})
        settings.function_choice_behavior.maximum_auto_invoke_attempts = self.settings.docflow_max_agent_turns
        return KernelArguments(settings=settings)

    async def backfill(self, doc_type: DocType, fields: dict[str, Any], calls: list[ToolCallRecord]) -> list[str]:
        """Control guard: deterministically call any policy-mandated tool the agent skipped."""
        assert self.mcp is not None
        called = {c.tool for c in calls if c.error is None}
        missing = [(n, a) for n, a in required_calls(doc_type, fields) if n not in called]
        token = _SOURCE.set("guard")
        try:
            for name, args in missing:
                fn = self.kernel.get_function(MCP_PLUGIN, name)
                try:
                    await self.kernel.invoke(fn, KernelArguments(**args))
                except Exception:  # recorded by the filter as an error -> MISSING_EVIDENCE downstream
                    pass
        finally:
            _SOURCE.reset(token)
        return [n for n, _ in missing]

    async def recommend(self, document: str, res: WorkflowResult, action: Action, route_to: str | None,
                        calls: list[ToolCallRecord], usage: Usage) -> None:
        checks = res.checks
        triggered = [c for c in checks if c.outcome_action is not None]
        clause_ids = {c.clause_id for c in checks}
        for c in calls:
            if c.tool == "search_policy" and isinstance(c.result, dict):
                clause_ids.update(cl["clause_id"] for cl in c.result.get("clauses", []))
        clauses = [cl for cid in sorted(clause_ids) if (cl := self.policy.get(cid))]
        allowed = {cl["clause_id"] for cl in clauses}
        evidence = grounding.evidence_numbers(document, res.fields, [c.detail for c in checks],
                                              [c.result for c in calls], [cl["text"] for cl in clauses])

        user = prompts.RECOMMENDATION_USER.format(
            action=action.value, route=f" -> route to {route_to}" if route_to else "",
            doc_type=res.doc_type.value if res.doc_type else "unknown",
            triggered="\n".join(f"- {c.check_id} [{c.status.value}] {c.detail}" for c in triggered) or "- none",
            checks="\n".join(f"- {c.check_id} {c.name}: {c.status.value} - {c.detail}" for c in checks),
            clauses="\n".join(f"- {cl['clause_id']} {cl['title']}: {cl['text']}" for cl in clauses),
            fields=json.dumps(res.fields, indent=1))
        history = ChatHistory(system_message=prompts.RECOMMENDATION_SYSTEM)
        history.add_user_message(user)
        settings = self.model.execution_settings(response_format=response_format(MemoDraft), max_tokens=6000)

        rec: Recommendation | None = None
        for attempt in (1, 2):
            res.recommendation_attempts = attempt
            msg = await self.model.service.get_chat_message_content(history, settings, kernel=self.kernel)
            usage.add_message(msg)
            try:
                draft = MemoDraft.model_validate_json(str(msg))
            except Exception:
                draft = MemoDraft(summary="", reasons=[])
            candidate = Recommendation(action=action, route_to=route_to, summary=draft.summary,
                                       reasons=draft.reasons, generated_by="llm")
            rep = grounding.verify(candidate, checks, allowed, evidence)
            if attempt == 1:
                res.first_attempt_grounding = rep
            if rep.grounded:
                rec, res.grounding = candidate, rep
                break
            history.add_assistant_message(str(msg))
            history.add_user_message(prompts.RECOMMENDATION_RETRY.format(
                problems="\n".join(f"- {p}" for p in grounding.problems(rep))))
        if rec is None:  # never ship an ungrounded memo: deterministic template from the checks
            rec = template_recommendation(action, route_to, checks)
            res.grounding = grounding.verify(rec, checks, allowed, evidence)
        res.recommendation = rec


def template_recommendation(action: Action, route_to: str | None, checks: list[Any]) -> Recommendation:
    triggered = [c for c in checks if c.outcome_action is not None]
    shown = triggered or [c for c in checks if c.status == CheckStatus.PASS][:3]
    reasons = [Reason(statement=f"{c.name}: {c.detail}", citations=[c.clause_id]) for c in shown]
    verb = {Action.APPROVE: "Approved automatically", Action.REJECT: "Rejected",
            Action.REQUEST_INFO: "Returned to the submitter for more information",
            Action.ROUTE_FOR_APPROVAL: f"Routed for approval to {route_to}",
            Action.HOLD_FOR_REVIEW: "Placed on hold for specialist review"}[action]
    lead = f" because of {', '.join(c.check_id for c in triggered)}" if triggered else "; all checks passed"
    return Recommendation(action=action, route_to=route_to, summary=f"{verb}{lead}.", reasons=reasons,
                          generated_by="template")
