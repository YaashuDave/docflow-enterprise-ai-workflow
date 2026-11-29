"""Builds Semantic Kernel chat services for each backend.

Azure OpenAI (AI Foundry) is the production target: key or Entra ID auth
(DefaultAzureCredential -> managed identity in Azure, `az login` locally), regional data
residency and private networking. Any OpenAI-compatible endpoint (vLLM on a GPU cluster,
Ollama, OpenAI) is supported through the same interface so the eval harness can compare
models without touching pipeline code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI
from semantic_kernel.connectors.ai.chat_completion_client_base import ChatCompletionClientBase
from semantic_kernel.connectors.ai.function_choice_behavior import FunctionChoiceBehavior
from semantic_kernel.connectors.ai.open_ai import (
    AzureChatCompletion,
    AzureChatPromptExecutionSettings,
    OpenAIChatPromptExecutionSettings,
)
from semantic_kernel.contents import ChatHistory

from docflow.config import Settings, get_settings

_REASONING_PREFIXES = ("gpt-5", "o1", "o3", "o4")

# USD per 1M tokens: (input, cached input, output). List prices; used for cost reporting only.
PRICING: dict[str, tuple[float, float, float]] = {
    "gpt-5.2": (1.75, 0.175, 14.0),
    "gpt-5-mini": (0.25, 0.025, 2.0),
    "gpt-5.1": (1.25, 0.125, 10.0),
    "gpt-4.1": (2.0, 0.5, 8.0),
    "gpt-4.1-mini": (0.4, 0.1, 1.6),
    "gpt-4o": (2.5, 1.25, 10.0),
    "gpt-4o-mini": (0.15, 0.075, 0.6),
}


@dataclass
class ChatModel:
    label: str  # human-readable, e.g. "azure:gpt-5.2"
    model_name: str
    service: ChatCompletionClientBase
    azure: bool
    reasoning: bool
    settings_cfg: Settings

    def execution_settings(self, *, response_format: dict[str, Any] | None = None,
                           tools: bool = False, max_tokens: int = 4000) -> OpenAIChatPromptExecutionSettings:
        cls = AzureChatPromptExecutionSettings if self.azure else OpenAIChatPromptExecutionSettings
        s = cls(service_id=self.label, max_completion_tokens=max_tokens)
        if self.reasoning:
            # reasoning models reject temperature/seed; effort trades latency+cost vs. quality
            if self.settings_cfg.docflow_reasoning_effort:
                s.reasoning_effort = self.settings_cfg.docflow_reasoning_effort
        else:
            s.temperature = 0.0
            s.seed = self.settings_cfg.docflow_seed
        if response_format is not None:
            s.response_format = response_format
        if tools:
            s.function_choice_behavior = FunctionChoiceBehavior.Auto()
            s.parallel_tool_calls = True
        return s

    def price(self) -> tuple[float, float, float]:
        name = self.model_name.lower()
        for key in sorted(PRICING, key=len, reverse=True):
            if key in name:
                return PRICING[key]
        return (0.0, 0.0, 0.0)  # self-hosted


def _is_reasoning(name: str, cfg: Settings) -> bool:
    if cfg.docflow_reasoning_model is not None:  # explicit override for opaque deployment names
        return cfg.docflow_reasoning_model
    n = name.lower().split("/")[-1]
    return any(p in n for p in _REASONING_PREFIXES)


def build_chat_model(settings: Settings | None = None, *, deployment: str | None = None,
                     provider: str | None = None, model_name: str | None = None) -> ChatModel:
    cfg = settings or get_settings()
    provider = provider or cfg.docflow_llm_provider
    if provider == "azure_openai":
        dep = deployment or cfg.azure_openai_chat_deployment
        if not (cfg.azure_openai_endpoint and dep):
            raise RuntimeError("Azure OpenAI selected but AZURE_OPENAI_ENDPOINT / AZURE_OPENAI_CHAT_DEPLOYMENT "
                               "are not set (see README > Configuration).")
        from openai import AsyncAzureOpenAI

        auth: dict[str, Any] = {}
        if cfg.azure_openai_api_key:
            auth["api_key"] = cfg.azure_openai_api_key
        else:
            from azure.identity import DefaultAzureCredential, get_bearer_token_provider

            auth["azure_ad_token_provider"] = get_bearer_token_provider(
                DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default")
        # Own client so we control retries: deployments have a tokens-per-minute quota, and the SDK honours the
        # 429 Retry-After header with exponential backoff. The default (2 retries) is too few for a 200-doc eval.
        client = AsyncAzureOpenAI(azure_endpoint=cfg.azure_openai_endpoint, api_version=cfg.azure_openai_api_version,
                                  max_retries=cfg.docflow_llm_max_retries, timeout=300, **auth)
        svc = AzureChatCompletion(service_id=f"azure:{dep}", deployment_name=dep, async_client=client)
        name = model_name or dep
        return ChatModel(f"azure:{dep}", name, svc, True, _is_reasoning(name, cfg), cfg)

    if provider == "openai_compatible":
        model = deployment or cfg.openai_model
        if not model:
            raise RuntimeError("openai_compatible selected but OPENAI_MODEL is not set.")
        client = AsyncOpenAI(base_url=cfg.openai_base_url, api_key=cfg.openai_api_key or "not-needed",
                             timeout=300, max_retries=3)
        from docflow.llm.toolcall_recovery import recovering_openai_service

        svc = recovering_openai_service(model, client)  # tolerant of malformed open-weights tool calls
        return ChatModel(f"oai:{model}", model, svc, False, _is_reasoning(model, cfg), cfg)
    if provider == "scripted_demo":  # offline demo / container smoke tests; answers come from gold labels
        import json

        from docflow.config import PROJECT_ROOT
        from docflow.llm.scripted import scripted_chat_model

        path = PROJECT_ROOT / "datasets" / "workflows_v1.jsonl"
        gold = {w["document"]: w["gold"] for w in map(json.loads, path.read_text(encoding="utf-8").splitlines())}
        return scripted_chat_model(gold, cfg)
    raise ValueError(f"Unknown provider {provider}")


@dataclass
class Usage:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    calls: int = 0

    def add_from_history(self, history: ChatHistory, start: int = 0) -> None:
        for msg in history.messages[start:]:
            self.add_message(msg)

    def add_message(self, msg: Any) -> None:
        u = (getattr(msg, "metadata", None) or {}).get("usage")
        if u is None:
            return
        self.calls += 1
        self.prompt_tokens += u.prompt_tokens or 0
        self.completion_tokens += u.completion_tokens or 0
        ptd = getattr(u, "prompt_tokens_details", None)
        if ptd is not None:
            self.cached_tokens += getattr(ptd, "cached_tokens", 0) or 0
        ctd = getattr(u, "completion_tokens_details", None)
        if ctd is not None:
            self.reasoning_tokens += getattr(ctd, "reasoning_tokens", 0) or 0

    def merge(self, other: Usage) -> None:
        for k in ("prompt_tokens", "cached_tokens", "completion_tokens", "reasoning_tokens", "calls"):
            setattr(self, k, getattr(self, k) + getattr(other, k))

    def cost(self, price: tuple[float, float, float]) -> float:
        inp, cached, out = price
        uncached = max(self.prompt_tokens - self.cached_tokens, 0)
        return (uncached * inp + self.cached_tokens * cached + self.completion_tokens * out) / 1_000_000
