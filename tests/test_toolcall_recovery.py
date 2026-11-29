from docflow.llm.toolcall_recovery import recover_tool_calls

# Verbatim shape of a Qwen2.5-14B (vLLM, fp16) turn that the hermes parser rejected.
OBSERVED = (
    '<tool_call>\n{"name": "enterprise-search_policy", "arguments": {"query": "vendor onboarding key controls"}}\n'
    '</tool_call>\n<tool_call>\n{"name": "enterprise-lookup_vendor", "arguments": {"name": "Beacon Logistics KK"}}\n'
    'ичество\n<tool_call>\n{"name": "enterprise-screen_sanctions", "arguments": {"entity_name": "Beacon Logistics KK",'
    ' "country": "Japan"}}\n</tool_call>\nEVIDENCE COMPLETE'
)


def test_recovers_all_calls_from_corrupted_turn() -> None:
    calls = recover_tool_calls(OBSERVED)
    assert [c["name"] for c in calls] == ["enterprise-search_policy", "enterprise-lookup_vendor",
                                          "enterprise-screen_sanctions"]
    assert calls[2]["arguments"] == {"entity_name": "Beacon Logistics KK", "country": "Japan"}


def test_plain_text_is_not_treated_as_tool_calls() -> None:
    assert recover_tool_calls("EVIDENCE COMPLETE") == []
    assert recover_tool_calls('Here is JSON {"name": "x", "arguments": {}} without tags') == []


async def test_sk_service_converts_recovered_calls(monkeypatch) -> None:
    from openai import AsyncOpenAI
    from semantic_kernel.connectors.ai.open_ai import OpenAIChatCompletion
    from semantic_kernel.contents import AuthorRole, ChatHistory, ChatMessageContent, FunctionCallContent

    from docflow.llm.toolcall_recovery import recovering_openai_service

    async def fake_parent(self, chat_history, settings):
        return [ChatMessageContent(role=AuthorRole.ASSISTANT, content=OBSERVED)]

    monkeypatch.setattr(OpenAIChatCompletion, "_inner_get_chat_message_contents", fake_parent)
    svc = recovering_openai_service("qwen", AsyncOpenAI(api_key="x", base_url="http://127.0.0.1:9"))
    [msg] = await svc._inner_get_chat_message_contents(ChatHistory(), None)
    calls = [i for i in msg.items if isinstance(i, FunctionCallContent)]
    assert [(c.plugin_name, c.function_name) for c in calls] == [
        ("enterprise", "search_policy"), ("enterprise", "lookup_vendor"), ("enterprise", "screen_sanctions")]
    assert msg.metadata["tool_call_recovery"] == 3 and not msg.content
    assert all(c.name for c in calls)  # vLLM rejects a history tool call whose function.name is null


async def test_sk_service_keeps_name_when_plugin_prefix_missing(monkeypatch) -> None:
    """Regression (WF-027, qwen14b-sk): a bare tool name used to produce name=None -> HTTP 400 next turn."""
    from openai import AsyncOpenAI
    from semantic_kernel.connectors.ai.open_ai import OpenAIChatCompletion
    from semantic_kernel.contents import AuthorRole, ChatHistory, ChatMessageContent, FunctionCallContent

    from docflow.llm.toolcall_recovery import recovering_openai_service

    async def fake_parent(self, chat_history, settings):
        text = '<tool_call>\n{"name": "lookup_vendor", "arguments": {"name": "Acme"}}\nичество'
        return [ChatMessageContent(role=AuthorRole.ASSISTANT, content=text)]

    monkeypatch.setattr(OpenAIChatCompletion, "_inner_get_chat_message_contents", fake_parent)
    svc = recovering_openai_service("qwen", AsyncOpenAI(api_key="x", base_url="http://127.0.0.1:9"))
    [msg] = await svc._inner_get_chat_message_contents(ChatHistory(), None)
    [call] = [i for i in msg.items if isinstance(i, FunctionCallContent)]
    assert call.name == "lookup_vendor" and call.function_name == "lookup_vendor"
