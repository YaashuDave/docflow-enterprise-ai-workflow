# Architecture & technology decisions

## 1. Problem

Back-office teams (AP, procurement, travel & expense, vendor master, IAM, contract management) read a
document, key its fields into a system, look things up in four or five systems of record, apply a
policy handbook, and decide: approve, reject, ask for information, route to an approver, or escalate.
**Docflow** automates that loop - *document -> extraction -> evidence (tools) -> request checks ->
grounded recommendation -> action* - and proves its quality with a repeatable evaluation harness.

## 2. Design principle: "LLM proposes, code disposes"

| Concern | Who does it | Why |
|---|---|---|
| Read an unstructured document, classify it, extract typed fields | **LLM** (structured outputs) | Layout/format variety is exactly what LLMs handle and templates don't |
| Decide which evidence to gather, call tools with the right arguments | **LLM agent** (Semantic Kernel + MCP tools) | Conditional, content-dependent tool use |
| Make sure mandatory controls were never skipped | **Control guard** (deterministic) | SOX-style controls must be guaranteed, not probabilistic |
| Apply policy and decide the action/approver | **Rules engine** (plain Python, 1 function per clause family) | Auditable, deterministic, unit-tested; same evidence = same decision |
| Explain the decision with clause citations | **LLM** | Readable memos for approvers/submitters |
| Verify the explanation is grounded | **Deterministic verifier** (+ independent Azure AI Evaluation judge) | No hallucinated clauses or numbers ship |

The LLM never approves anything on its own authority, and every tool is read-only. Failures are
*closed*: missing evidence, tool errors, or pipeline exceptions produce `HOLD_FOR_REVIEW`, never an approval.

## 3. Component view

```
                 +-------------------------------- FastAPI (async) ---------------------------------+
 upload / JSON ->| POST /v1/workflows  -> background task -> DocflowRuntime.run()   /review (HITL)   |
                 +------------------------------------------|----------------------------------------+
                                                            v
  0 security screen (regex, SEC-1)                                      Semantic Kernel Kernel
  1 classify+extract ---- strict JSON schema ----> Azure OpenAI / vLLM   |- chat service (Azure / OpenAI-compatible)
  2 investigate ---- ChatCompletionAgent, auto function calling -------> |- MCP plugin (stdio | streamable HTTP)
  3 control guard ---- control matrix -> kernel.invoke(missing tools) -> |- function-invocation filter = audit log
  4 rules engine (pure Python)  -> action + route_to + checks                         |
  5 recommendation memo ---- strict JSON schema ----> LLM                              v
  6 grounding verifier -> 1 repair attempt -> template fallback       MCP server (FastMCP, read-only tools)
                                                                      vendor master | POs | paid ledger | HRIS
  LangChain: policy handbook -> MarkdownHeaderTextSplitter -> BM25    budgets | contracts | sanctions | SoD | FX
             retriever (search_policy tool); PDF/text loaders         search_policy (LangChain BM25)
```

Code map: `pipeline/runtime.py` (stages), `mcp_server/server.py` (tools), `tools/impl.py` (tool logic),
`rules/engine.py` + `rules/control_matrix.py` (policy), `retrieval/policy_index.py` (LangChain),
`pipeline/grounding.py` (verifier), `evals/*` (harness), `api/app.py` (service),
`agents_alt/langgraph_runtime.py` (comparison agent).

## 4. Technology decisions, alternatives, and what would go wrong with them

### Python
The entire agent/LLM ecosystem (SK, LangChain, MCP SDK, Azure AI Evaluation, vLLM) is first-class in
Python. *Alternative:* C#/.NET - SK and MCP are also first-class there and it is a good choice for a
.NET shop, but the evaluation/data tooling (pandas-style analysis, LangChain loaders, vLLM) is weaker.

### Azure OpenAI on Azure AI Foundry (the model platform)
- Enterprise controls: Entra ID / managed identity (no keys in code - `DefaultAzureCredential` is wired in
  `llm/factory.py`), private endpoints, regional data residency, customer data not used for training,
  built-in content filtering, Microsoft enterprise agreement and SLA.
- Same models as OpenAI (GPT-5.x family), structured outputs and parallel tool calling.
- *Alternative - OpenAI API directly:* same models, but no VNet/private endpoint, separate procurement
  and data-processing terms; most enterprises with Microsoft estates won't approve it for finance data.
- *Alternative - self-hosted open weights (vLLM):* full data control and zero per-token cost, but you own
  GPUs, scaling, patching and model quality. We **measure** this option (Qwen2.5-14B on vLLM) with the
  identical harness rather than argue about it - see the report.
- *Alternative - AWS Bedrock / Google Vertex:* fine platforms; the deciding factor is the enterprise's
  existing cloud and identity estate (Entra ID, M365, Azure landing zone).

### Semantic Kernel (orchestration / agent runtime)
- First-party Azure OpenAI connector with Entra ID auth; GA v1.x API (no breaking churn across minors).
- **Filters**: the function-invocation filter is one choke point where every tool call is audited
  (`_audit_filter`) - the same hook is where allow-lists, PII redaction or human approval for any
  future write-tool go. This is the main governance argument.
- Native MCP plugins (`MCPStdioPlugin`, `MCPStreamableHttpPlugin`), `ChatCompletionAgent` with
  automatic function calling, and identical concepts in .NET/Java for mixed enterprise teams.
- *Alternative - LangChain/LangGraph agents:* very capable (graph state, checkpoints). Its agent APIs
  have churned repeatedly (AgentExecutor -> LangGraph prebuilt -> `create_agent`), and Azure identity
  and governance hooks are community-maintained. We implemented the *same* investigation stage in
  LangGraph over the *same* MCP server (`agents_alt/`) and compare them with the harness.
- *Alternative - Microsoft Agent Framework:* the successor to SK + AutoGen (1.0 GA April 2026).
  For a brand-new project it is the forward-looking choice. SK v1.x remains supported, and this
  design keeps SK confined to `pipeline/runtime.py` + `llm/factory.py`: tools are MCP and the
  policy is plain Python, so migrating touches the orchestration layer only.
- *Alternative - raw OpenAI SDK loop:* fewer dependencies, but you re-implement tool schemas, the
  auto-invocation loop, retries, filters and multi-provider support.

### LangChain (ingestion + retrieval, deliberately not the agent loop)
- Loaders (`PyPDFLoader`), `MarkdownHeaderTextSplitter` (clause-level chunks keyed by clause id) and
  `BM25Retriever` behind a uniform retriever interface - swapping to a hybrid retriever (e.g. BM25 +
  Azure AI Search vectors via `EnsembleRetriever`) is a one-line change when the corpus grows.
- **Why BM25 and no vector DB:** ~32 short clauses written in precise compliance vocabulary; queries
  reuse that vocabulary. Lexical retrieval is exact, explainable to an auditor, needs no embedding calls
  or extra infrastructure; tests assert every clause is retrieved at k=3. A vector store would add cost
  and a failure mode (semantic near-misses between e.g. AP-4 "duplicate invoice" and VEN-2 "duplicate
  vendor") with no measurable recall gain at this scale.
- *Why not LangChain for everything:* one framework per concern keeps each replaceable; SK owns the
  Azure-governed agent loop, LangChain owns document plumbing.

### MCP - Model Context Protocol (tool layer)
- One tool implementation, many clients: the SK agent, the LangGraph agent, Claude Desktop / VS Code /
  Copilot Studio all consume the same server; nothing is re-wrapped per framework (demonstrated: the
  LangGraph variant needed zero tool changes).
- Process and credential isolation: the tool server owns system-of-record access; the agent process
  never sees those credentials. Deployed separately (streamable HTTP; `docker-compose.yml`), scaled
  and audited independently. Read-only annotations (`readOnlyHint`) are explicit in the contract.
- Security: DNS-rebinding protection stays enabled with an explicit host allow-list.
- *Alternative - framework-native tools (SK plugins / LangChain `@tool`):* simpler in-process, but
  couples tools to one framework and one process; every new client re-implements them.
- *Alternative - direct REST/OpenAPI tools:* workable, but no standard discovery, schema or
  annotation semantics for LLM clients.
- Trade-off: an extra hop. Measured tool latency is single-digit milliseconds over stdio (see traces).

### FastAPI (service layer)
- The stack is asyncio end to end (SK, MCP client, OpenAI SDK) - an async framework avoids thread-pool
  bridging; Pydantic models are shared by the API contract, the LLM structured-output schemas and the
  eval harness; automatic OpenAPI docs for integrators.
- *Alternatives:* Flask (sync, no built-in validation), Django (heavy ORM/admin we don't need),
  Azure Functions (cold starts, execution limits for multi-second LLM pipelines; FastAPI can still be
  hosted there or in Azure Container Apps).

### Structured outputs (strict JSON schema) for extraction and memos
Constrained decoding eliminates malformed JSON, missing keys and invented enum values before accuracy
is measured. Nullable fields keep "not in the document" representable, which removes a major
hallucination incentive.

### Deterministic rules engine instead of letting the LLM decide
An LLM deciding spend approvals would make the outcome probabilistic and the audit trail a paragraph of
prose. The engine encodes each handbook clause, returns per-check evidence, and is validated against
hand-written gold labels on all 200 workflows (oracle test: 0 mismatches).

## 5. Safety properties (each covered by tests)

- **Fail closed** - missing evidence -> `MISSING_EVIDENCE` -> `HOLD_FOR_REVIEW`; pipeline error -> hold.
- **Control guard** - mandatory tool calls the agent skipped are backfilled and attributed (`source=guard`),
  so they count against the agent's tool-selection score but never against the business outcome.
- **Prompt injection** - documents are fenced as data in every prompt; a deterministic screen forces
  `HOLD_FOR_REVIEW` (SEC-1) regardless of model output; no false positives on business courtesy.
- **Least privilege** - every tool is read-only; actions happen in the workflow layer after the decision.
- **Grounded memos** - citations must reference clauses actually provided; every number must appear in
  the evidence; one repair attempt, then a deterministic template. Ungrounded text never ships.
- **Human in the loop** - routed / held items wait in `pending_review`; reviewer accept/override is recorded.

## 6. Production path on Azure (not deployed in this repo)

Azure Container Apps (API, MCP server) on a VNet, Azure OpenAI via private endpoint with managed identity,
Key Vault for secrets, Cosmos DB/PostgreSQL behind the `Store` interface, Application Insights via
OpenTelemetry (SK emits OTel spans), Azure Document Intelligence in front of ingestion for scanned PDFs,
and Azure AI Search when the policy corpus outgrows BM25.

## Service hardening decisions

| Decision | Chosen | Alternatives considered | Why |
|---|---|---|---|
| Workflow store | SQLite (WAL) behind a small `Store` interface | PostgreSQL, Cosmos DB, Redis | Zero-infrastructure durability for a single API replica; the interface (create/update/get/list/audit) maps 1:1 to a PostgreSQL table or a Cosmos container. **Limitation:** SQLite is single-node, so scaling past one replica requires the swap. Redis was rejected: an audit trail must be durable, not a cache. |
| Audit trail | Append-only table, no update/delete path | Application logs only | Logs rotate and are not queryable per workflow; a controls auditor needs "who decided what, when, overriding which recommendation" per item. |
| Identity | Entra ID access tokens (App Roles) + API keys for service accounts | App-managed users/passwords, a shared secret | Reviewer rights are managed by IT in Entra (groups → roles), not in this app. The reviewer identity comes from the token, never from the request body, which also makes segregation of duties enforceable (no self-review). |
| Reviewer UI | One static page served by FastAPI (no build step) | React/Next.js app, Power Apps, Teams-only | The console's only job is triage and decision with full evidence. A SPA framework adds a toolchain without adding capability here. In a Microsoft shop the natural next step is a Teams adaptive card that calls the same `/review` endpoint; the API is the product. **Limitation:** Entra sign-in in the browser (MSAL.js) is not wired, so the console works in `none` / `api_key` modes. |
| Observability | OpenTelemetry (SK's native `gen_ai` spans + one span per stage), exporter by env var | Vendor SDK directly, LangSmith | Vendor-neutral. The same code sends to Application Insights in Azure or to any OTLP backend locally (Aspire dashboard in compose). Spans carry metadata only; prompt and document content are excluded for PII reasons. LangSmith only sees LangChain/LangGraph and is a third-party data processor. |
| Quality gates | `docflow gate` with two CI tiers: scripted plumbing gate on every push (free) + manual model gate on Azure (~$0.60 / 40 workflows) | Run the model eval on every push | Model evals cost money and are non-deterministic. The scripted gate catches wiring regressions deterministically; the model gate runs before merging prompt, tool, model or framework changes. |
