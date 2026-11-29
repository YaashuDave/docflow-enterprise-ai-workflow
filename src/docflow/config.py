"""Runtime configuration, loaded from environment variables / `.env` (pydantic-settings)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parent.parent
DATA_DIR = PACKAGE_DIR / "data"
RUNS_DIR = PROJECT_ROOT / "runs"

ReasoningEffort = Literal["none", "minimal", "low", "medium", "high"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    docflow_llm_provider: Literal["azure_openai", "openai_compatible", "scripted_demo"] = "azure_openai"
    # Remote MCP tool server (streamable HTTP). Empty -> spawn the stdio server as a child process.
    docflow_mcp_url: str | None = None

    # Azure AI Foundry / Azure OpenAI
    azure_openai_endpoint: str | None = None

    @field_validator("azure_openai_endpoint")
    @classmethod
    def _resource_root(cls, v: str | None) -> str | None:
        """Accept an Azure AI Foundry *project* endpoint (.../api/projects/<name>) as well as a resource
        endpoint: chat completions are served from the resource root, so the project path is dropped."""
        if not v:
            return v
        v = v.strip().rstrip("/")
        return v.split("/api/projects/")[0]
    azure_openai_api_key: str | None = None  # empty -> Entra ID (DefaultAzureCredential)
    azure_openai_api_version: str = "2025-04-01-preview"
    azure_openai_chat_deployment: str | None = None
    azure_openai_mini_deployment: str | None = None
    azure_openai_judge_deployment: str | None = None
    azure_docintel_endpoint: str | None = None  # Azure AI Document Intelligence (scanned docs / images)
    azure_docintel_key: str | None = None  # empty -> Entra ID

    # Any OpenAI-compatible endpoint: vLLM (GPU cluster), Ollama (/v1), OpenAI
    openai_base_url: str | None = None
    openai_api_key: str | None = None
    openai_model: str | None = None

    # Pipeline behaviour
    docflow_control_guard: bool = True  # backfill mandatory tool calls the agent skipped
    docflow_reasoning_effort: ReasoningEffort | None = "low"  # only sent to reasoning models
    docflow_reasoning_model: bool | None = None  # None = infer from model name
    # --- API service
    docflow_auth_mode: Literal["none", "api_key", "entra"] = "none"
    docflow_api_keys: str | None = None  # "<key>=<principal>:<role>|<role>;..." (api_key mode)
    entra_tenant_id: str | None = None
    entra_audience: str | None = None  # API app registration client id or App ID URI
    docflow_db_path: str = str(PROJECT_ROOT / "var" / "docflow.db")  # ":memory:" for tests
    docflow_otel: bool = False  # OpenTelemetry tracing (OTLP / Azure Monitor exporters by env)
    docflow_tool_scoping: bool = False  # expose only the per-doc-type tool menu to the agent
    docflow_llm_max_retries: int = 8  # 429/5xx retries (Retry-After honoured)
    docflow_max_agent_turns: int = 6
    docflow_seed: int = 7


@lru_cache
def get_settings() -> Settings:
    return Settings()
