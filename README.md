# DocFlow — Enterprise AI Workflow & Evaluation Harness

[![ci](https://github.com/YaashuDave/docflow-enterprise-ai-workflow/actions/workflows/ci.yml/badge.svg)](https://github.com/YaashuDave/docflow-enterprise-ai-workflow/actions/workflows/ci.yml)

A **document-to-action agent** for back-office operations: invoices, purchase requests, expense
reports, vendor onboarding, system-access requests and contract renewals.
- **What it does.** It reads the document, gathers evidence from enterprise systems through **MCP**
  tools, applies company policy, and either completes the request automatically or routes it to the
  right person with a cited, verified recommendation.
- **How it's built.** **Semantic Kernel**, **LangChain**, **MCP**, **FastAPI** and **Azure OpenAI**,
  with a repeatable **evaluation harness** over 200 gold-labelled workflows.

![DocFlow architecture](docs/architecture.svg)

## Results

GPT-5.2 on Azure OpenAI, measured on 200 dev and 200 held-out workflows:

| Metric | Result |
|---|---|
| **Task accuracy** (correct action and approver) | **100%** (dev) · **100%** (held-out) |
| **Tool-selection accuracy** (exact evidence set, agent only) | **100%** · **100%** |
| **Groundedness** (deterministic verifier · independent Azure AI Evaluation judge) | **100%** · **200 / 200 pass** |
| **Manual processing reduction** (touch model) | **87.6%**, the dataset's ceiling |
| Wrong auto-approvals | **0** in every run, every model |
| Cost / latency per workflow | ~$0.015 · ~8 s median |

The **stress test** used a weaker self-hosted model, Qwen2.5-14B on vLLM:
- **Tool use dropped:** it picked the exact tool set only 81.5% of the time.
- **Outcomes held:** task accuracy stayed at **99%** with **zero** wrong approvals, because the control
  guard and fail-closed rules absorbed its mistakes.
- **Without the guard:** accuracy fell to 94%, and every extra error was a safe hold, never a wrong
  approval.

Full tables, ablations (model × framework × guard), failure analysis and caveats are in
[`docs/REPORT.md`](docs/REPORT.md).

## Approach

**The LLM proposes; deterministic code decides.**
- **The LLM's jobs.** It reads the document (strict JSON-schema extraction), decides which evidence
  to fetch (a Semantic Kernel agent calling read-only MCP tools), and explains the outcome (a memo
  citing policy clauses).
- **The rules engine decides.** It encodes the policy handbook and makes the decision: approve,
  reject, request information, route to the right approver, or hold.
- **Safety nets:**
  - a **control guard** fetches any mandatory evidence the agent skipped;
  - missing evidence or any error **fails closed** to human review;
  - a **grounding verifier** rejects memos with uncited claims or numbers not found in the evidence.

| Layer | Choice | Why (alternative considered) |
|---|---|---|
| Models | Azure OpenAI (GPT-5.2) | Entra ID, private networking, data residency. Self-hosted vLLM is measured as the alternative |
| Agent runtime | Semantic Kernel | Function-invocation filters audit every tool call; Azure-native auth. LangGraph is implemented and compared |
| Tools | MCP server (read-only) | One tool layer for any client, with credential isolation. Framework-native tools would tie tools to one framework |
| Retrieval | LangChain + BM25 | 32 precise policy clauses, so exact and explainable retrieval beats a vector DB at this scale |
| Decisions | Python rules engine | Deterministic, testable and auditable. An LLM deciding spend would be probabilistic |
| Service | FastAPI | Async end to end, and Pydantic models shared with the LLM schemas and the evals |
| Evaluation | Own harness + Azure AI Evaluation | Gold labels written from policy, held-out set, ablations, independent judge, CI gates |

The reasoning behind every choice, and what would go wrong with the alternatives, is in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

**Enterprise features:**
- **Access.** Entra ID / API-key authentication with roles, and segregation of duties (no
  self-review).
- **Records.** A durable store with an append-only audit trail, and a reviewer console.
- **Operations.** OpenTelemetry tracing, Docker deployment, and CI quality gates.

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
| `src/docflow/pipeline/` | Semantic Kernel pipeline (extract → agent → guard → rules → memo) and grounding verifier |
| `src/docflow/mcp_server/`, `tools/` | MCP tool server (10 read-only tools) and the tool logic |
| `src/docflow/rules/` | Rules engine and control matrix |
| `src/docflow/retrieval/` | LangChain clause splitter + BM25 policy retriever |
| `src/docflow/agents_alt/` | LangGraph agent over the same MCP server (comparison) |
| `src/docflow/api/` | FastAPI service, auth, durable store + audit trail, reviewer console (`static/`) |
| `src/docflow/evals/` | Metrics, runner, reports, judge, CI gate |
| `src/docflow/realdocs/`, `ingest/` | Real scanned-receipt benchmark (SROIE/CORD), Document Intelligence OCR |
| `src/docflow/datagen/` | Deterministic generator: reference data, dev and held-out workflows |
| `datasets/` | `workflows_v1.jsonl` (dev), `workflows_holdout_v1.jsonl` (held-out) |
| `runs/<name>/` | Published benchmark results: `summary.json`, `report.md` |
| `docs/` | `REPORT.md` (results), `ARCHITECTURE.md` (decisions), `architecture.svg` |

## License

[MIT](LICENSE)
