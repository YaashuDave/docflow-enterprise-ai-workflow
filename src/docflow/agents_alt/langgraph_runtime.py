"""Comparison agent: LangGraph ReAct loop over the SAME MCP server (langchain-mcp-adapters).

Only stage 2 (investigate) changes; extraction, rules, memo and verifier are inherited from the
Semantic Kernel runtime. That makes the comparison a controlled experiment on the orchestration
framework, and demonstrates the MCP argument: the tool server is reused verbatim by a second
framework with zero tool code changes.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from langgraph.prebuilt import create_react_agent

from docflow.config import Settings, get_settings
from docflow.domain.models import DocType, ToolCallRecord
from docflow.llm import prompts
from docflow.llm.factory import ChatModel, Usage
from docflow.pipeline.runtime import _CALLS, DocflowRuntime
from docflow.rules.control_matrix import TOOL_MENU


def build_langchain_model(settings: Settings | None = None, deployment: str | None = None,
                          provider: str | None = None) -> BaseChatModel:
    cfg = settings or get_settings()
    provider = provider or cfg.docflow_llm_provider
    if provider == "azure_openai":
        from langchain_openai import AzureChatOpenAI

        dep = deployment or cfg.azure_openai_chat_deployment
        kw: dict[str, Any] = {}
        if "gpt-5" in (dep or "").lower() or cfg.docflow_reasoning_model:
            kw["reasoning_effort"] = cfg.docflow_reasoning_effort
        else:
            kw["temperature"] = 0
        return AzureChatOpenAI(azure_deployment=dep, azure_endpoint=cfg.azure_openai_endpoint,
                               api_key=cfg.azure_openai_api_key, api_version=cfg.azure_openai_api_version,
                               max_retries=3, **kw)
    from langchain_openai import ChatOpenAI

    from docflow.llm.toolcall_recovery import recover_tool_calls

    class RecoveringChatOpenAI(ChatOpenAI):
        """Same tolerant tool-call recovery as the SK path, so the framework comparison stays fair."""

        def _create_chat_result(self, response: Any, generation_info: Any = None) -> Any:
            result = super()._create_chat_result(response, generation_info)
            for gen in result.generations:
                msg = gen.message
                if isinstance(msg, AIMessage) and not msg.tool_calls:
                    calls = recover_tool_calls(str(msg.content))
                    if calls:
                        msg.tool_calls = [{"name": c["name"], "args": c["arguments"], "id": f"recovered_{i}",
                                           "type": "tool_call"} for i, c in enumerate(calls)]
                        msg.content = ""
                        msg.additional_kwargs["tool_call_recovery"] = len(calls)
            return result

    return RecoveringChatOpenAI(model=deployment or cfg.openai_model, base_url=cfg.openai_base_url,
                                api_key=cfg.openai_api_key or "not-needed", temperature=0, max_retries=3)


def _parse(content: Any) -> Any:
    if isinstance(content, list):
        content = "".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    try:
        return json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return content


class LangGraphRuntime(DocflowRuntime):
    def __init__(self, settings: Settings | None = None, chat_model: ChatModel | None = None,
                 lc_model: BaseChatModel | None = None, control_guard: bool | None = None) -> None:
        super().__init__(settings, chat_model, control_guard)
        self.lc_model = lc_model or build_langchain_model(self.settings)
        self.lg_agent: Any = None
        self.lg_scoped: dict[DocType, Any] = {}

    async def __aenter__(self) -> LangGraphRuntime:
        await super().__aenter__()
        client = MultiServerMCPClient({"enterprise": {"transport": "stdio", "command": sys.executable,
                                                      "args": ["-m", "docflow.mcp_server"]}})
        session = await self._stack.enter_async_context(client.session("enterprise"))
        tools = await load_mcp_tools(session)
        prompt = SystemMessage(prompts.AGENT_INSTRUCTIONS)
        self.lg_agent = create_react_agent(self.lc_model, tools, prompt=prompt)
        if self.settings.docflow_tool_scoping:  # same least-privilege menu as the SK path
            self.lg_scoped = {dt: create_react_agent(self.lc_model, [t for t in tools if t.name in menu], prompt=prompt)
                              for dt, menu in TOOL_MENU.items()}
        return self

    async def investigate(self, document: str, doc_type: DocType, fields: dict[str, Any],
                          usage: Usage) -> list[dict[str, Any]]:
        task = prompts.AGENT_TASK.format(doc_type=doc_type.value, fields=json.dumps(fields, indent=1),
                                         document=document)
        agent = self.lg_scoped.get(doc_type, self.lg_agent)
        state = await agent.ainvoke({"messages": [HumanMessage(task)]},
                                            {"recursion_limit": 2 * self.settings.docflow_max_agent_turns + 1})
        calls = _CALLS.get()
        results = {m.tool_call_id: m for m in state["messages"] if isinstance(m, ToolMessage)}
        transcript = [{"role": "assistant", "text": str(m.content)[:600],
                       "tool_calls": [tc["name"] for tc in m.tool_calls], "tool_results": [],
                       "recovered": bool(m.additional_kwargs.get("tool_call_recovery"))}
                      for m in state["messages"] if isinstance(m, AIMessage)]
        for m in state["messages"]:
            if not isinstance(m, AIMessage):
                continue
            um = m.usage_metadata or {}
            if um:
                usage.calls += 1
                usage.prompt_tokens += um.get("input_tokens", 0)
                usage.completion_tokens += um.get("output_tokens", 0)
                usage.cached_tokens += (um.get("input_token_details") or {}).get("cache_read", 0)
                usage.reasoning_tokens += (um.get("output_token_details") or {}).get("reasoning", 0)
            for tc in m.tool_calls:
                tm = results.get(tc["id"])
                err = tm.content if tm is not None and tm.status == "error" else None
                if calls is not None:
                    calls.append(ToolCallRecord(tool=tc["name"], arguments=tc["args"],
                                                result=_parse(tm.content) if tm is not None and not err else None,
                                                error=str(err) if err else None, source="agent"))
        return transcript
