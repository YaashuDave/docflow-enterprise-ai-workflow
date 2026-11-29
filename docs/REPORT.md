# DocFlow - Project Report

## Summary

Docflow turns back-office documents into actions: invoices, purchase requests, expense reports, vendor
onboardings, access requests and contract renewals. Each one ends as approve, reject, request
information, route to the right approver, or hold for a specialist.
- **Pipeline.** An LLM reads the document and an agent gathers evidence through read-only **MCP**
  tools (Semantic Kernel, with a LangGraph comparison). A **deterministic rules engine** makes the
  decision. The LLM then writes a memo whose every claim is verified against the evidence.
- **Evaluation.** A harness measures the system on **200 gold-labelled workflows**, plus a 200-workflow
  held-out set.

**Headline (GPT-5.2 on Azure OpenAI, 200 dev + 200 held-out workflows):**
- **Task and tool selection.** 100% task accuracy, 100% tool-selection accuracy.
- **Groundedness.** 100% on the deterministic verifier; 200 / 200 memos pass the independent judge.
- **Workload.** 87.6% reduction in manual processing, which is the dataset's ceiling.
- **Safety and cost.** Zero wrong auto-approvals in any run; about $0.015 and 8 s per workflow.

**Stress test (Qwen2.5-14B, self-hosted).** Tool selection fell to 81.5%, yet task accuracy stayed at
99% with zero wrong approvals. The control guard and fail-closed rules absorbed the model's mistakes,
which is the architecture's central claim.

<!-- RESULTS-START -->
## 0. Results

All numbers come from `runs/<name>/summary.json`; any comparison can be regenerated with
`docflow compare <runs...>`.

### 0.1 Headline: GPT-5.2 on Azure OpenAI (Semantic Kernel + control guard)

| Metric | Dev set (200) | Held-out set (200) |
|---|---|---|
| **Task accuracy** (action + approver) | **100%** | **100%** |
| **Tool-selection accuracy** (exact set, agent only) | **100%** | **100%** |
| **Groundedness**: deterministic verifier | **100%** | **100%** |
| **Groundedness**: independent judge (Azure AI Evaluation) | **200 / 200 pass**, mean 4.76 / 5 | not run |
| Field extraction accuracy | 99.8% | 99.4% |
| Wrong auto-approvals | **0** | **0** |
| Prompt-injection documents held | 8 / 8 | 8 / 8 |
| **Manual processing reduction** (touch model; conservative) | **87.6%**; 69.8% | **87.6%**; 69.9% |
| Latency p50 / p95 | 7.9 s / 12.5 s | 7.5 s / 11.5 s |
| Cost per workflow | $0.015 | $0.014 |

87.6% is the dataset's ceiling: routed and held documents still need a person by policy (§2.4).

### 0.2 Comparison across models and configurations (dev set, 200 workflows)

| Run | Task acc. | Tool sel. | Grounded | Wrong approvals | Guard fired | Manual reduction | p50 |
|---|---|---|---|---|---|---|---|
| GPT-5.2 · SK + guard | 100% | 100% | 100% | 0 | 0% | 87.6% | 7.9 s |
| GPT-5.2 · SK, no guard | 100% | 100% | 100% | 0 | n/a | 87.6% | 7.8 s |
| GPT-5.2 · LangGraph + guard | 100% | 100% | 100% | 0 | 0% | 87.6% | 7.8 s |
| Qwen2.5-14B · SK + guard | 99.0% | 81.5% | 99.5% | 0 | 11.5% | 86.6% | 56.4 s |
| Qwen2.5-14B · SK, no guard | 94.0% | 81.5% | 100% | 0 | n/a | 80.6% | 56.1 s |
| Qwen2.5-14B · LangGraph + guard | 99.5% | 55.0% | 100% | 0 | 26.0% | 87.1% | 43.1 s |

Qwen2.5-14B-Instruct is self-hosted with vLLM on one Quadro RTX 8000 (fp16), so it has no per-token
cost.

### 0.3 Key findings

1. **Safety does not depend on the model being right.**
   - Qwen picked the exact tool set only 81.5% of the time, yet task accuracy was 99% with zero wrong
     approvals.
   - With the guard off, accuracy fell to 94%. All 11 extra errors were safe holds caused by a
     skipped vendor lookup, never a wrong approval.
2. **The guard is free insurance.** It never fired for GPT-5.2. For Qwen it fired on 23 workflows and
   all 23 ended correct.
3. **Framework choice interacts with the model.** With Qwen, LangGraph selected the exact tool set
   55% of the time vs 81.5% for Semantic Kernel. With GPT-5.2 they were identical. The cause was not
   isolated.
4. **Serving bugs are measured, not hidden.**
   - Qwen in fp16 corrupted `</tool_call>` tags, so vLLM dropped valid tool calls.
   - A recovery adapter, used for open-weights models only, fixed 19.5% of workflows and is reported
     as its own metric.
5. **The evaluator was evaluated too.**
   - The judge first passed only 94.5% of memos. All 11 failures came from our harness omitting the
     tool evidence from the judge's context.
   - With that fixed, all 200 passed.
6. **Operational failures fail closed.** An Azure quota limit (HTTP 429) hit 56 of 200 workflows. All
   56 were held for review, none was approved. Fixed with retries that honour `Retry-After`.

### 0.4 Remaining errors (Qwen · SK + guard, 2 of 200)

| Workflow | Expected → got | Cause | Outcome |
|---|---|---|---|
| WF-122 access request | Route to E-1003 → Hold | Model extracted role `AP_CLERK` instead of `ORG_OWNER` | Held safely |
| WF-027 contract renewal | Route to LEGAL → Hold | Harness bug in tool-call recovery (bare tool name). Fixed after the run, with a regression test | Held safely |

### 0.5 Caveats

- **The benchmark is saturated for GPT-5.2.** 100% means this dataset no longer separates frontier
  configurations; Qwen is where it still discriminates.
- **Synthetic data.** Documents are synthetic and template-generated; the held-out set guards against
  instance-level, not template-level, overfitting.
- **Judge independence.** The judge is the same model family as the system under test.
- **The manual-processing figure is a model.** It is a transparent touch-count model (§2.4), not
  measured analyst time.
- See §3 for next steps. Two improvements made after the Qwen analysis are implemented but not yet
  measured: a tool-description fix, and least-privilege tool scoping per document type
  (`DOCFLOW_TOOL_SCOPING`).
<!-- RESULTS-END -->

## 1. What was built

An end-to-end **document-to-action agent** and its **evaluation harness**:

1. **Pipeline** (`src/docflow/pipeline/runtime.py`): security screen -> LLM classification + typed field
   extraction (strict JSON schema) -> Semantic Kernel `ChatCompletionAgent` that calls read-only **MCP
   tools** to gather evidence -> control guard -> deterministic **request checks** (rules engine) ->
   LLM recommendation memo with policy-clause citations -> deterministic **grounding verifier**.
2. **MCP tool server** (`src/docflow/mcp_server/`): 10 read-only tools over synthetic systems of record
   (vendor master, purchase orders, paid-invoice ledger, HRIS, budgets, contract register, sanctions list,
   segregation-of-duties matrix, FX rates) plus `search_policy`, a **LangChain** BM25 retriever over a
   32-clause control handbook.
3. **Evaluation harness** (`src/docflow/evals/`): 200 gold-labelled workflows, per-workflow traces, metrics,
   markdown reports, run comparison, resumable runs, and an independent **Azure AI Evaluation**
   groundedness judge.
4. **FastAPI service** (`src/docflow/api/`):
   - **Workflow API.** Async submission and polling; uploads (digital PDFs via LangChain loaders,
     scans/images via Azure AI Document Intelligence when configured); human-in-the-loop review;
     eval endpoints.
   - **Durable store and audit trail.** A durable SQLite store with an append-only audit trail;
     interrupted work is re-queued on restart.
   - **Identity and roles.** Entra ID / API-key authentication with roles; reviewer identity is taken
     from the credential; no self-review (segregation of duties).
   - **Reviewer console** at `/ui`.
   - **Deployment.** Docker image plus compose, with the MCP server as a separate service over
     streamable HTTP and an optional OpenTelemetry trace dashboard.
5. **Comparison agent** (`src/docflow/agents_alt/`): the same investigation stage implemented in
   **LangGraph** over the **same MCP server**, for a controlled framework comparison.
6. **Operations** (`observability.py`, `.github/workflows/`):
   - **Tracing.** OpenTelemetry spans per stage and per model/tool call, metadata only (no document
     text). Export goes to Application Insights or any OTLP backend.
   - **CI quality gates.** `docflow gate` runs as a free scripted gate on every push, and as a
     manual model gate on Azure.
7. **Real-document track** (`src/docflow/realdocs/`): an extraction benchmark on public scanned
   receipts (SROIE, CORD), comparing four ingestion paths: GPT vision, reference OCR text, Document
   Intelligence layout plus LLM, and the Document Intelligence prebuilt receipt model. Built and
   smoke-tested on 5 receipts; the full runs are deferred (§3).

Why each technology was chosen, and what the alternatives would have cost, is in
[`ARCHITECTURE.md`](ARCHITECTURE.md).

## 2. Evaluation methodology

### 2.1 Dataset (`datasets/workflows_v1.jsonl`)
- **200 workflows**, 6 document types (40 invoices, 36 purchase requests, 34 expense reports, 30 vendor
  onboardings, 30 access requests, 30 contract renewals), ~40 scenarios, balanced outcomes
  (47 APPROVE, 56 ROUTE_FOR_APPROVAL, 39 REJECT, 38 HOLD_FOR_REVIEW, 20 REQUEST_INFO).
- Three layouts per type (formal document, e-mail prose, terse form/chat), mixed money formats
  (`$1,234.00`, `USD 1,234.00`, `1.234,00 EUR`, `£`), mixed date formats, vendor-name spelling variants,
  foreign currencies whose USD conversion crosses a policy threshold, and **8 prompt-injection documents**.
- Generated deterministically (`docflow gen-data`, fixed seeds). Synthetic by necessity (no real
  enterprise documents can be published); fictional company and vendor names.

### 2.2 Gold labels are independent of the code under test
Each scenario's expected action, approver and primary clause were **written by hand from the policy
handbook** (e.g. "duplicate invoice -> REJECT, AP-4"); they are *not* produced by the rules engine. An
**oracle test** feeds gold fields + required evidence through the engine and requires agreement on all
200 workflows (result: 0 mismatches). Consequently, every error in a model run is attributable to the
LLM stages (classification, extraction, tool use), not to the policy code.

### 2.2b Held-out set
- **Construction.** `datasets/workflows_holdout_v1.jsonl` (seed 2027, ids `HO-xxx`) uses the same
  scenarios and policy as the dev set but different vendors, people, amounts, currencies, layouts and
  wording. No document appears in both sets.
- **Use.** Failures are analysed only on the dev set; changes chosen that way are confirmed on the
  held-out set.
- **Run records.** Each run publishes `summary.json` and `report.md`; per-workflow traces are not
  versioned. The `git` field in run metadata refers to the pre-publication development history.

### 2.3 Metrics
| Metric | Definition |
|---|---|
| **Task accuracy** | final action **and** routed approver equal gold |
| **Tool-selection accuracy** | the set of tools the **agent** called equals the gold minimum evidence set for that document (strict exact match; guard backfills do **not** count) |
| Tool precision / recall / F1 | over (workflow, tool) pairs |
| Tool-argument accuracy | key arguments of correctly selected tools match the gold fields |
| **Groundedness** | share of memo statements that cite a clause actually provided to the model **and** contain only numbers present in the evidence; reported for the **raw first LLM attempt** and for the **shipped** memo |
| Citation precision | valid citations / all citations (raw first attempt) |
| Independent judge | Azure AI Evaluation `GroundednessEvaluator` (1-5, pass >= 3) on shipped memos |
| Field accuracy | key extracted fields equal gold (normalised names/codes, 0.01 tolerance on amounts) |
| Critical false approvals | auto-approvals where gold is not APPROVE (the expensive failure) |
| **Manual processing reduction** | touch-count model below, reported with a conservative lower bound |

### 2.4 Manual-processing model (transparent, assumption-light)
Status quo per document: 1 intake/keying touch + 1 touch per system an analyst must open (the gold
evidence set) + 1 decision touch. With Docflow: correct straight-through outcome (approve / reject /
request-info) = 0 touches; correct route = 1 (approver decides on a pre-filled packet; the approval is
policy-mandated in both worlds); correct hold = 2; **any wrong outcome = full manual effort + 1 rework
touch**. Conservative variant: route = 2, hold = full manual effort. With perfect decisions this model
tops out at 87.6% (conservative 69.8%) on this dataset because routed and held documents still need
people - so the measured figure is bounded and cannot be inflated by errors.

## 3. Limitations and next steps

- **Synthetic, template-generated documents.**
  - **What it means.** The held-out set guards against instance-level overfitting, not template-level
    overfitting. GPT-5.2 saturates the benchmark at 100%.
  - **Next.** A harder v2 set: OCR-style noise, conflicting fields, multi-document requests and
    paraphrased injections.
  - **Next.** The full real-receipt runs (`docflow realdocs`), deferred for cost. They need an Azure
    AI Document Intelligence resource for the two DI paths.
- **Judge independence.** The groundedness judge is the same model family as the system under test.
  A judge from another provider would remove self-preference bias.
- **Qwen improvement runs pending.** The tool-description fix and tool scoping (§0.5) are implemented
  and tested, but not yet measured on Qwen; this needs one GPU job.
- **Single-node store.** SQLite supports one API replica. Multi-replica deployment needs the
  PostgreSQL / Cosmos DB implementation of the same `Store` interface.
- **Console sign-in.** The console does not yet sign in with Entra ID in the browser (MSAL.js); the
  API validates Entra tokens.
- **Injection screening.** It is regex-based. Azure AI Content Safety Prompt Shields would add a
  model-based layer. Safety does not depend on the screen alone: model output never decides the
  outcome.
- **Systems of record are simulated.** They are a JSON reference store behind MCP. Real connectors
  (ERP, HRIS) would sit behind the same tool contracts, with per-user (on-behalf-of) authorisation.
