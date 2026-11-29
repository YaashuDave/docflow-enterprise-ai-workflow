# Docflow - Enterprise AI Workflow & Evaluation Harness

A document-to-action agent for back-office operations (invoices, purchase requests, expense reports,
vendor onboarding, system-access requests, contract renewals), built on **Semantic Kernel**, **MCP**
tools, **LangChain** retrieval, **Azure OpenAI (AI Foundry)** and **FastAPI**, with a repeatable
evaluation harness that measures task accuracy, tool-selection accuracy and groundedness on 200
gold-labelled workflows.

- Architecture and the reasoning behind every technology choice: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- Results, methodology, ablations and limitations: [`docs/REPORT.md`](docs/REPORT.md)

## How it works

```
document -> [security screen] -> [classify + extract: LLM, strict JSON schema]
         -> [investigate: SK agent calls read-only MCP tools] -> [control guard: backfill skipped controls]
         -> [rules engine: deterministic policy checks -> action + approver]
         -> [memo: LLM with clause citations] -> [grounding verifier] -> API / human review
```

The LLM extracts, gathers evidence and explains; deterministic code decides. Missing evidence fails
closed to `HOLD_FOR_REVIEW`.

## Quick start

```bash
uv sync                                   # Python 3.12 environment
uv run pytest -q                          # 73 offline tests (no API keys needed)
# create a local .env (never committed) with the settings in 'Configuration' below

uv run docflow eval --name gpt52 --backend azure          # 200-workflow evaluation
uv run docflow eval --name gpt52-lg --backend azure --agent langgraph
uv run docflow judge gpt52                                 # Azure AI Evaluation groundedness judge
uv run docflow compare gpt52 gpt52-lg                      # side-by-side table

uv run docflow eval --name gpt52-ho --backend azure --dataset holdout   # held-out set
uv run docflow gate gpt52                                  # CI quality gate (exit 1 below thresholds)

uv run docflow serve-api                                   # console http://127.0.0.1:8000/ui , API /docs
docker compose up --build                                  # API + MCP server as separate services
docker compose --profile observability up --build          # + OpenTelemetry trace dashboard on :18888
```

Other backends: any OpenAI-compatible endpoint (`DOCFLOW_LLM_PROVIDER=openai_compatible`,
`OPENAI_BASE_URL=...`) - used for the self-hosted Qwen2.5-14B comparison on vLLM.
`DOCFLOW_LLM_PROVIDER=scripted_demo` runs the full system offline with gold-label answers (plumbing
demo only - never reported as model accuracy).

## Configuration

Settings are read from environment variables or a local `.env` file. `.env` is git-ignored and must
never be committed. Minimum for Azure OpenAI: the first three rows.

| Variable | Purpose |
|---|---|
| `AZURE_OPENAI_ENDPOINT` | Azure OpenAI / AI Foundry resource endpoint (a Foundry *project* URL is accepted) |
| `AZURE_OPENAI_API_KEY` | API key; leave unset to use Entra ID (`DefaultAzureCredential`) |
| `AZURE_OPENAI_CHAT_DEPLOYMENT` | Deployment name, e.g. `gpt-5.2` |
| `AZURE_OPENAI_API_VERSION` | Defaults to `2025-04-01-preview` |
| `AZURE_OPENAI_JUDGE_DEPLOYMENT` | Optional separate deployment for the groundedness judge |
| `DOCFLOW_LLM_PROVIDER` | `azure_openai` (default), `openai_compatible` (vLLM etc.), `scripted_demo` (offline) |
| `OPENAI_BASE_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL` | OpenAI-compatible endpoint, e.g. a self-hosted vLLM server |
| `DOCFLOW_CONTROL_GUARD`, `DOCFLOW_TOOL_SCOPING`, `DOCFLOW_REASONING_EFFORT` | Pipeline switches (defaults: on, off, `low`) |
| `DOCFLOW_AUTH_MODE` | `none` (dev), `api_key`, or `entra` |
| `DOCFLOW_API_KEYS` | `api_key` mode: `<key>=<name>:<role>|<role>;...` (roles: submitter, reviewer, admin) |
| `ENTRA_TENANT_ID`, `ENTRA_AUDIENCE` | `entra` mode: tenant and API app id / App ID URI |
| `DOCFLOW_DB_PATH` | Workflow store location (default `var/docflow.db`) |
| `DOCFLOW_OTEL`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `APPLICATIONINSIGHTS_CONNECTION_STRING` | Tracing |
| `AZURE_DOCINTEL_ENDPOINT`, `AZURE_DOCINTEL_KEY` | Azure AI Document Intelligence for scans/images |

## How people use it

Docflow is a **back-end service with a small reviewer console**, not a website that end users log in to
for every task. Documents arrive from wherever they already live; people only see the items that need
a human.

| Who | How | Where in the code |
|---|---|---|
| **Upstream systems** (shared AP inbox, ERP, ticketing, SharePoint drop folder) | `POST /v1/workflows` (text) or `/v1/workflows/upload` (PDF, scan, image), typically from a Logic App / Power Automate flow or a Graph mail webhook. Straight-through results (approve / reject / request-info) go back to the source system with no human touch. | `api/app.py` |
| **Reviewers / approvers** | The console at `/ui`: work queue, the recommendation and memo with clause citations, every policy check, the tool evidence (and whether the agent or the control guard fetched it), the source document, the audit trail; accept or override (override needs a written reason). | `api/static/index.html` |
| **Developers / AI clients** | The MCP tool server can be plugged into Claude Desktop, VS Code / GitHub Copilot or Copilot Studio as-is. | `mcp_server/` |
| **Platform / ML team** | `docflow eval` / `compare` / `gate` and the `/v1/evals` endpoints; traces in Application Insights or any OTLP backend. | `evals/`, `observability.py` |

Enterprise controls in the service:
- **Identity and roles.** Microsoft Entra ID tokens (App Roles `submitter` / `reviewer` / `admin`), or
  API keys for service accounts. The reviewer is always the authenticated caller, and a person cannot
  review their own submission (segregation of duties).
- **Durable store and audit trail.** An append-only audit trail records who submitted, what the
  system decided and who reviewed. Work interrupted by a restart is re-queued.
- **OpenTelemetry tracing.** Spans are created per stage and per model/tool call; they carry metadata
  only, no document text.

A production rollout would add a Teams adaptive card or e-mail notification to approvers (calling the
same review endpoint) and swap SQLite for PostgreSQL / Cosmos DB behind the same `Store` interface.

## Repository layout

| Path | What |
|---|---|
| `src/docflow/pipeline/runtime.py` | Semantic Kernel pipeline: extraction, MCP agent, guard, rules, memo, verifier |
| `src/docflow/mcp_server/` | MCP tool server (FastMCP): 10 read-only enterprise tools |
| `src/docflow/tools/impl.py` | Tool logic over the synthetic systems of record |
| `src/docflow/rules/` | Rules engine (policy checks -> action) and control matrix |
| `src/docflow/retrieval/` | LangChain clause splitter + BM25 policy retriever |
| `src/docflow/pipeline/grounding.py` | Deterministic groundedness verifier |
| `src/docflow/evals/` | Metrics, runner, reports, Azure AI Evaluation judge |
| `src/docflow/agents_alt/` | LangGraph agent over the same MCP server (comparison) |
| `src/docflow/api/app.py` | FastAPI service with human-in-the-loop review |
| `src/docflow/datagen/` | Deterministic generator: reference data + 200 gold workflows |
| `src/docflow/data/policies/policy_handbook.md` | The control handbook (citation corpus) |
| `datasets/workflows_v1.jsonl` | The evaluation set |
| `runs/<name>/` | Per-run `results.jsonl` (full traces), `summary.json`, `report.md` |
