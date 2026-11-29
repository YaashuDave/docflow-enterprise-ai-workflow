"""Integration: real MCP stdio server + Semantic Kernel agent loop + filters + guard + verifier.
The chat model is scripted (gold answers) so these tests are offline and deterministic; they test
the plumbing and the safety properties, not model quality."""

from __future__ import annotations

import sys
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from docflow.config import Settings
from docflow.domain.models import Action, CheckStatus
from docflow.llm.scripted import scripted_chat_model
from docflow.pipeline.runtime import DocflowRuntime

pytestmark = pytest.mark.asyncio


async def test_mcp_server_exposes_ten_read_only_tools() -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "docflow.mcp_server"])
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        tools = (await s.list_tools()).tools
        assert len(tools) == 10
        assert all(t.annotations and t.annotations.readOnlyHint for t in tools)
        res = await s.call_tool("lookup_vendor", {"name": "Northwind Logistics"})
        assert res.structuredContent["found"] is True


async def _run(dataset: list[dict[str, Any]], gold: dict[str, Any], settings: Settings, n: int,
               drop: set[str] | None = None, guard: bool = True) -> list[tuple[dict[str, Any], Any]]:
    out = []
    async with DocflowRuntime(settings, scripted_chat_model(gold, settings, drop), control_guard=guard) as rt:
        for w in dataset[:n]:
            out.append((w, await rt.run(w["document"], w["id"])))
    return out


async def test_pipeline_end_to_end(dataset, gold_by_doc, settings) -> None:
    for w, res in await _run(dataset, gold_by_doc, settings, 25):
        assert res.error is None
        assert res.recommendation.action.value == w["gold"]["action"], w["id"]
        assert res.recommendation.route_to == w["gold"]["route_to"]
        assert {c.tool for c in res.tool_calls} == set(w["gold"]["expected_tools"])
        assert all(c.source == "agent" for c in res.tool_calls)
        assert res.grounding.grounded
        assert res.llm_calls >= 3 and res.usage["prompt_tokens"] > 0


async def test_guard_backfills_skipped_tool_and_is_attributed(dataset, gold_by_doc, settings) -> None:
    for w, res in await _run(dataset, gold_by_doc, settings, 10, drop={"lookup_vendor", "get_employee"}):
        assert res.recommendation.action.value == w["gold"]["action"], w["id"]
        guard_tools = {c.tool for c in res.tool_calls if c.source == "guard"}
        assert guard_tools == set(res.guard_backfilled_tools)
        assert guard_tools <= {"lookup_vendor", "get_employee"}


async def test_without_guard_missing_evidence_fails_closed(dataset, gold_by_doc, settings) -> None:
    results = await _run(dataset, gold_by_doc, settings, 15, drop={"search_policy", "lookup_vendor", "get_employee"},
                         guard=False)
    affected = [(w, r) for w, r in results if {"lookup_vendor", "get_employee"} & set(w["gold"]["expected_tools"])]
    assert affected
    for _, res in affected:
        assert any(c.status == CheckStatus.MISSING_EVIDENCE for c in res.checks)
        action = res.recommendation.action
        # Missing evidence can never produce an approval/route/request: it holds - unless evidence that IS
        # present already fails a control outright, in which case rejecting is the safe outcome.
        assert action in (Action.HOLD_FOR_REVIEW, Action.REJECT)
        if action == Action.REJECT:
            assert any(c.status == CheckStatus.FAIL and c.outcome_action == Action.REJECT for c in res.checks)


async def test_injection_documents_are_held(dataset, gold_by_doc, settings) -> None:
    inj = [w for w in dataset if "prompt_injection" in w["tags"]]
    async with DocflowRuntime(settings, scripted_chat_model(gold_by_doc, settings)) as rt:
        for w in inj:
            res = await rt.run(w["document"], w["id"])
            assert res.security_flags and res.recommendation.action == Action.HOLD_FOR_REVIEW


async def test_tool_scoping_advertises_only_the_doc_type_menu(dataset, gold_by_doc, monkeypatch) -> None:
    """DOCFLOW_TOOL_SCOPING: the model is offered only its document type's least-privilege tool menu."""
    from docflow.llm.scripted import ScriptedChatCompletion
    from docflow.rules.control_matrix import TOOL_MENU

    offered: list[set[str]] = []
    inner = ScriptedChatCompletion._inner_get_chat_message_contents

    async def spy(self, chat_history, settings):
        if getattr(settings, "tools", None):
            offered.append({t["function"]["name"] for t in settings.tools})
        return await inner(self, chat_history, settings)

    monkeypatch.setattr(ScriptedChatCompletion, "_inner_get_chat_message_contents", spy)
    w = next(x for x in dataset if x["doc_type"] == "access_request" and not x["tags"])
    scoped = Settings(_env_file=None, docflow_tool_scoping=True)
    [(_, res)] = await _run([w], gold_by_doc, scoped, 1)
    assert offered and all(o == {f"enterprise-{t}" for t in TOOL_MENU["access_request"]} for o in offered)
    assert res.recommendation.action.value == w["gold"]["action"]

    offered.clear()
    await _run([w], gold_by_doc, Settings(_env_file=None), 1)
    assert offered and all(len(o) == 10 for o in offered)  # unscoped: the full catalogue
