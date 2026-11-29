"""Tolerant tool-call recovery for open-weights models served through OpenAI-compatible APIs.

Observed on Qwen2.5-14B-Instruct served by vLLM in fp16 (RTX 8000, no bf16): the model selects the
right tools but corrupts the closing `</tool_call>` tag of the second call (it emits a stray token),
so vLLM's hermes parser rejects the whole turn and returns it as plain text with zero tool calls.

This adapter decodes `{"name": ..., "arguments": {...}}` objects from such text and turns them into
proper tool calls. Every recovery is flagged in message metadata and reported as its own metric
(`tool_call_recovery_rate`), so it never silently inflates tool-selection accuracy. Used only for the
`openai_compatible` provider; Azure OpenAI returns native structured tool calls.
"""

from __future__ import annotations

import json
import re
from typing import Any

from openai import AsyncOpenAI
from semantic_kernel.connectors.ai.open_ai import OpenAIChatCompletion
from semantic_kernel.contents import ChatMessageContent, FunctionCallContent, TextContent

_START = re.compile(r'\{\s*"name"\s*:')


def recover_tool_calls(text: str) -> list[dict[str, Any]]:
    """Return [{"name": str, "arguments": dict}] for every well-formed call object embedded in text."""
    if not text or "<tool_call>" not in text:
        return []
    dec = json.JSONDecoder()
    calls: list[dict[str, Any]] = []
    for m in _START.finditer(text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("name"), str) and isinstance(obj.get("arguments"), dict):
            calls.append({"name": obj["name"], "arguments": obj["arguments"]})
    return calls


class RecoveringOpenAIChatCompletion(OpenAIChatCompletion):
    async def _inner_get_chat_message_contents(self, chat_history: Any, settings: Any) -> list[ChatMessageContent]:
        messages = await super()._inner_get_chat_message_contents(chat_history, settings)
        for msg in messages:
            if any(isinstance(i, FunctionCallContent) for i in msg.items):
                continue
            calls = recover_tool_calls(msg.content or "")
            if not calls:
                continue
            items: list[Any] = []
            for n, c in enumerate(calls):
                # Pass the raw name and let SK split "plugin-function". Splitting here left `name=None` for a
                # bare name (model dropped the plugin prefix), which vLLM then rejected with HTTP 400 on the
                # next turn (seen once in 200 workflows). With the raw name, SK reports "function not found"
                # back to the model as a normal tool error instead.
                items.append(FunctionCallContent(id=f"recovered_{n}", name=c["name"],
                                                 arguments=json.dumps(c["arguments"])))
            msg.items = [i for i in msg.items if not isinstance(i, TextContent)] + items
            msg.metadata = {**(msg.metadata or {}), "tool_call_recovery": len(calls)}
        return messages


def recovering_openai_service(model: str, client: AsyncOpenAI) -> RecoveringOpenAIChatCompletion:
    return RecoveringOpenAIChatCompletion(ai_model_id=model, service_id=f"oai:{model}", async_client=client)
