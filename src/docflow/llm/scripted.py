"""Scripted chat service for offline integration tests (NOT a model benchmark).

It plugs into Semantic Kernel exactly like a real model - SK's auto function-calling loop,
the MCP plugin, the audit filter, the control guard and the grounding verifier all run for
real - but its *answers* come from gold labels. That validates the plumbing end to end
without network access or API cost. Reports label such runs `scripted` and never present
them as model accuracy.

`drop_tools` lets tests simulate an agent that forgets a tool, to exercise the guard.
"""

from __future__ import annotations

import json
import re
from typing import Any

from openai import AsyncOpenAI
from semantic_kernel.connectors.ai.completion_usage import CompletionUsage
from semantic_kernel.connectors.ai.open_ai import OpenAIChatCompletion
from semantic_kernel.contents import AuthorRole, ChatHistory, ChatMessageContent, FunctionCallContent

from docflow.config import Settings
from docflow.domain.models import DocType
from docflow.llm.factory import ChatModel
from docflow.rules.control_matrix import required_calls


def _gold_to_fields(doc_type: str, fields: dict[str, Any]) -> dict[str, Any]:
    f = dict(fields)
    if doc_type == "expense_report":
        f.pop("line_count", None)
        f["lines"] = [{"date": ln["date"], "category": ln["category"], "description": ln["category"],
                       "amount": ln["amount"], "receipt_attached": ln["receipt_attached"]} for ln in f["lines"]]
    return f


class ScriptedChatCompletion(OpenAIChatCompletion):
    def __init__(self, gold_by_document: dict[str, dict[str, Any]], drop_tools: set[str] | None = None) -> None:
        super().__init__(ai_model_id="scripted", service_id="scripted",
                         async_client=AsyncOpenAI(api_key="unused", base_url="http://127.0.0.1:9"))
        object.__setattr__(self, "_gold", gold_by_document)
        object.__setattr__(self, "_drop", drop_tools or set())

    def _gold_for(self, text: str) -> dict[str, Any]:
        for doc, gold in self._gold.items():  # type: ignore[attr-defined]
            if doc.strip() in text:
                return gold
        raise KeyError("document not in scripted gold set")

    async def _inner_get_chat_message_contents(self, chat_history: ChatHistory, settings: Any) -> list[
            ChatMessageContent]:
        usage = CompletionUsage(prompt_tokens=800, completion_tokens=120)
        rf = getattr(settings, "response_format", None)
        name = rf["json_schema"]["name"] if isinstance(rf, dict) else None
        first_user = next(m for m in chat_history.messages if m.role == AuthorRole.USER).content

        if name == "ExtractionEnvelope":
            gold = self._gold_for(first_user)
            env: dict[str, Any] = {t.value: None for t in DocType}
            env["doc_type"] = gold["doc_type"]
            env[gold["doc_type"]] = _gold_to_fields(gold["doc_type"], gold["fields"])
            return [ChatMessageContent(role=AuthorRole.ASSISTANT, content=json.dumps(env),
                                       metadata={"usage": usage})]

        if name == "MemoDraft":
            last_user = next(m for m in chat_history.messages if m.role == AuthorRole.USER).content
            trig = re.findall(r"^- ([A-Z]{2,4}-\d+) \[[A-Z_]+\] (.*)$", last_user.split("ALL_CHECKS:")[0], re.M)
            if not trig:
                trig = re.findall(r"^- ([A-Z]{2,4}-\d+) [^:]+: PASS - (.*)$", last_user, re.M)[:2]
            reasons = [{"statement": detail, "citations": [cid]} for cid, detail in trig]
            action = re.search(r"DECISION: (\S+)", last_user).group(1)  # type: ignore[union-attr]
            memo = {"summary": f"Decision: {action}.", "reasons": reasons}
            return [ChatMessageContent(role=AuthorRole.ASSISTANT, content=json.dumps(memo),
                                       metadata={"usage": usage})]

        # agent turn: first call -> tool calls; after tool results -> done
        if chat_history.messages and chat_history.messages[-1].role == AuthorRole.TOOL:
            return [ChatMessageContent(role=AuthorRole.ASSISTANT, content="EVIDENCE COMPLETE",
                                       metadata={"usage": usage})]
        m = re.search(r"Document type: (\w+)\nExtracted fields \(JSON\):\n(.*?)\n\n<document>", first_user, re.S)
        assert m, "unexpected agent task format"
        doc_type, fields = DocType(m.group(1)), json.loads(m.group(2))
        items = [FunctionCallContent(id=f"call_{i}", plugin_name="enterprise", function_name=n,
                                     arguments=json.dumps(a))
                 for i, (n, a) in enumerate(required_calls(doc_type, fields))
                 if n not in self._drop]  # type: ignore[attr-defined]
        return [ChatMessageContent(role=AuthorRole.ASSISTANT, items=items, metadata={"usage": usage})]


def scripted_chat_model(gold_by_document: dict[str, dict[str, Any]], settings: Settings,
                        drop_tools: set[str] | None = None) -> ChatModel:
    svc = ScriptedChatCompletion(gold_by_document, drop_tools)
    return ChatModel("scripted", "scripted", svc, azure=False, reasoning=False, settings_cfg=settings)
