"""The LangGraph variant reuses the same MCP server; a scripted LangChain chat model drives it offline."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from docflow.agents_alt.langgraph_runtime import LangGraphRuntime
from docflow.domain.models import DocType
from docflow.llm.scripted import scripted_chat_model
from docflow.rules.control_matrix import required_calls

pytestmark = pytest.mark.asyncio


class ScriptedLC(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedLC:
        return self

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None,
                  **kwargs: Any) -> ChatResult:
        if isinstance(messages[-1], ToolMessage):
            msg = AIMessage("EVIDENCE COMPLETE")
        else:
            m = re.search(r"Document type: (\w+)\nExtracted fields \(JSON\):\n(.*?)\n\n<document>",
                          str(messages[-1].content), re.S)
            calls = required_calls(DocType(m.group(1)), json.loads(m.group(2)))
            msg = AIMessage("", tool_calls=[{"name": n, "args": a, "id": f"c{i}"} for i, (n, a) in enumerate(calls)],
                            usage_metadata={"input_tokens": 500, "output_tokens": 50, "total_tokens": 550})
        return ChatResult(generations=[ChatGeneration(message=msg)])


async def test_langgraph_agent_over_same_mcp_server(dataset, gold_by_doc, settings) -> None:
    async with LangGraphRuntime(settings, scripted_chat_model(gold_by_doc, settings), lc_model=ScriptedLC()) as rt:
        for w in dataset[:12]:
            res = await rt.run(w["document"], w["id"])
            assert res.error is None, res.error
            assert {c.tool for c in res.tool_calls if c.source == "agent"} == set(w["gold"]["expected_tools"])
            assert res.guard_backfilled_tools == []
            assert res.recommendation.action.value == w["gold"]["action"]
