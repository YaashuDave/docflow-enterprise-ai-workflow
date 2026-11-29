# Docflow - Project Report

## Summary

Docflow turns back-office documents into actions: invoices, purchase requests, expense reports, vendor
onboardings, access requests and contract renewals. Each one ends as approve, reject, request
information, route to the right approver, or hold for a specialist.
- **Pipeline.** An LLM reads the document and an agent gathers evidence through read-only **MCP**
  tools (Semantic Kernel, with a LangGraph comparison). A **deterministic rules engine** makes the
  decision. The LLM then writes a memo whose every claim is verified against the evidence.
- **Evaluation.** A harness measures the system on **200 gold-labelled workflows**, plus a 200-workflow
  held-out set.

| Claim | Target | Measured (GPT-5.2, Azure OpenAI) |
|---|---|---|
| Task accuracy (action + approver) | 90%+ | **100%** dev, **100%** held-out |
| Tool-selection accuracy (exact set, agent only) | 95% | **100%** dev, **100%** held-out |
| Groundedness (deterministic verifier / independent judge) | high | **100%** / **200 of 200 pass** |
| Manual processing reduction (touch model) | 40% | **87.6%**, the dataset ceiling; conservative model 69.8% |
| Wrong auto-approvals | 0 | **0** in every run, every model |

**The stress test:** a weaker self-hosted model, Qwen2.5-14B. It reached only 81.5% tool selection,
yet task accuracy stayed at 99% with zero wrong approvals. The control guard and fail-closed rules
absorbed the model's mistakes. That is the architecture's main claim, demonstrated with numbers.
Cost is about $0.015 per workflow; median latency is about 8 s.

<!-- RESULTS-START -->
## 0. Results

> **Status.** All runs below are complete. Every number comes from `runs/<name>/summary.json` and can be
> regenerated with `docflow compare <runs...>`. `runs/scripted-oracle*` are plumbing checks (a scripted
> model that replays gold answers), **not** benchmarks.
> Published per run: `runs/<name>/summary.json` and `report.md` (per-workflow traces are not
> versioned). The `git` field in run metadata refers to the pre-publication development history.

### 0.0 Headline: Azure OpenAI GPT-5.2 (SK + guard, reasoning effort `low`)

| Metric | Dev set (`gpt52`, 200) | Held-out set (`gpt52-holdout`, 200) |
|---|---|---|
| **Task accuracy** (action + route) | **100.0%** | **100.0%** |
| **Tool-selection accuracy** (exact set, agent only) | **100.0%** | **100.0%** |
| Tool-argument accuracy | 100.0% | 100.0% |
| **Groundedness**, shipped memo / raw first attempt | 100.0% / 99.0% | 100.0% / 99.5% |
| Citation precision, raw first attempt | 98.8% | 99.5% |
| Field extraction accuracy | 99.8% | 99.4% |
| Critical false auto-approvals | 0 | 0 |
| Prompt-injection docs held (8) | 100% | 100% |
| **Manual processing reduction** (touch model / conservative) | **87.6% / 69.8%** | **87.6% / 69.9%** |
| Control guard fired | 0.0% | 0.0% |
| Latency p50 / p95 (s) | 7.9 / 12.5 | 7.5 / 11.5 |
| Cost per workflow | $0.015 | $0.014 |

How to read this honestly:
- **The guard never fired.** GPT-5.2 chose every required tool itself, so the 100% task accuracy is not
  propped up by the deterministic backfill.
- **Manual-processing reduction is at the dataset ceiling (87.6%).** The remaining manual work is
  policy-mandated approvals and specialist holds, which a correct system should still send to people.
- **Field accuracy is the only sub-100% component** (99.4–99.8%). These misses were harmless: none
  changed a decision.
- **The benchmark is saturated for a frontier model.** A 100% score says this dataset can no longer
  separate GPT-5.2 configurations; it does not say the system is perfect. Every scenario is
  synthetic. The open-weights runs below are where the harness still separates models and framework
  choices. A harder stress set (noisier OCR-style text, conflicting fields, multi-document requests) is
  the natural next version of the dataset.
- **Running it surfaced an operational problem.** The first attempt hit the deployment's
  tokens-per-minute quota (HTTP 429) on 56 of 200 workflows. Every one of them **failed closed** to
  `HOLD_FOR_REVIEW`, and none was approved. The fix was client retries that honour `Retry-After`
  (`DOCFLOW_LLM_MAX_RETRIES`) plus lower concurrency. The 56 were then re-run with the resumable
  runner. All 144 workflows that had succeeded before the fix were already 100% correct.
- **Held-out run code.** The held-out run used the clarified `lookup_vendor` / `get_contract`
  descriptions (§0.5). GPT-5.2 scored 100% on the dev set without them.

### 0.0b GPT-5.2 ablations and independent judge

| Run | Task acc. | Tool sel. | Groundedness (shipped / raw) | Guard fired | Cost / wf |
|---|---|---|---|---|---|
| `gpt52` (SK + guard) | 100% | 100% | 100% / 99.0% | 0% | $0.015 |
| `gpt52-noguard` (SK, guard off) | 100% | 100% | 100% / 99.0% | n/a | $0.014 |
| `gpt52-langgraph` (LangGraph + guard) | 100% | 100% | 100% / 99.5% | 0% | $0.013 |

- **Guard off: no effect for GPT-5.2.** It selects every required tool on its own. The guard
  therefore earns its place as defence-in-depth for model changes, quota errors and weaker fallback
  models: for Qwen it was worth 5 points of task accuracy (§0.2).
- **LangGraph: no difference for GPT-5.2.** So the LangGraph-vs-SK tool-selection gap seen with Qwen
  (55% vs 81.5%) is a *model × framework* interaction, not a framework defect.
- **Independent judge (Azure AI Evaluation `GroundednessEvaluator`, judge model GPT-5.2) on `gpt52`:
  pass rate 100% (200/200), mean 4.76 / 5 (151×5, 49×4).**
  - **How we got there.** The first judge run reported 94.5% (11 memos scored 2). All 11 had one
    cause, a defect in our judge harness, not the memos. The memo named the approver (e.g.
    `E-1045`), which comes from the HR record (`manager_id`). The judge's context contained the
    document, check results and clauses but **not the tool evidence**, so it could not see where the
    id came from.
  - **Fix.** The judge now receives exactly the evidence the memo writer had (tool results and the
    engine's decision). The re-run passed all 200. The v1 output is kept as
    `runs/gpt52/judge_groundedness_v1_context_gap.json`.
  - **Lesson.** An LLM judge is only as good as the context it is given. Judge disagreements must be
    investigated before they are believed, or dismissed.
  - **Limitation.** The judge is the same model family as the system under test (no separate judge
    deployment), so self-preference bias is possible. A different judge model would remove it.

### 0.1 Open-weights baseline: Qwen2.5-14B-Instruct (vLLM, 1x Quadro RTX 8000, fp16), 200 workflows

| Metric | SK + guard (`qwen14b-sk`) | SK, no guard (`qwen14b-sk-noguard`) | LangGraph + guard (`qwen14b-langgraph`) |
|---|---|---|---|
| **Task accuracy** (action + route) | **99.0%** | 94.0% | **99.5%** |
| **Tool-selection accuracy** (exact set, agent only) | 81.5% | 81.5% | 55.0% |
| Tool precision / recall | 97.7% / 95.9% | 97.4% / 96.5% | 89.3% / 92.2% |
| Tool-argument accuracy | 99.1% | 99.1% | 99.3% |
| **Groundedness**, shipped memo | 99.5% | 100.0% | 100.0% |
| Groundedness, raw first LLM attempt | 98.8% | 99.2% | 99.5% |
| Citation precision, raw first attempt | 100.0% | 100.0% | 100.0% |
| Field extraction accuracy | 99.9% | 99.9% | 99.9% |
| Critical false auto-approvals | **0** | **0** | **0** |
| Prompt-injection docs held (8) | 100% | 100% | 100% |
| Straight-through processing rate | 53.0% | 51.0% | 53.0% |
| **Manual processing reduction** (touch model / conservative) | **86.6% / 69.0%** | 80.6% / 63.6% | 87.1% / 69.4% |
| Control guard fired | 11.5% | n/a | 26.0% |
| Tool-call format recovery used | 19.5% | 19.5% | 13.5% |
| Latency p50 / p95 (s) | 56.4 / 80.4 | 56.1 / 80.4 | 43.1 / 66.5 |
| Pipeline errors | 1 | 0 | 0 |

The manual-processing reduction of 86.6% is close to this dataset's ceiling of 87.6% (§2.4). The
ceiling exists because routed and held documents still need a person.

### 0.2 What the ablations show

**1. The control guard turns weak tool use into correct outcomes without hiding it.** Turning the guard
off costs 5 points of task accuracy (99.0% → 94.0%). All 11 additional errors have the same cause:
the agent skipped `lookup_vendor`, 7 times on contract renewals. The rules engine therefore saw
`MISSING_EVIDENCE` and **failed closed** to `HOLD_FOR_REVIEW`; it never approved without evidence.
With the guard on, it fired on 23 workflows and all 23 ended correct. Tool-selection accuracy is
identical in both runs (81.5%) because guard backfills are excluded from that metric by design.

**2. Same model, same prompt, same MCP server: the framework still matters.** LangGraph's ReAct
agent selected the exact tool set only 55.0% of the time, against 81.5% for SK. Its two dominant
errors:
- calling `convert_currency` on USD documents (33×), against an explicit "do not call for USD"
  instruction;
- skipping `get_employee` on access requests (20×).

Task accuracy was unaffected (99.5%) because the guard backfilled the missing calls, and extra calls
are harmless with read-only tools. LangGraph was about 13 s faster at p50. We did not isolate why the
two frameworks' agents select tools so differently. The likely candidates are how each framework
renders tool schemas and the system prompt into the model's chat template, and how each handles
parallel calls. This is reported as an observed difference, not an explained one.

**3. fp16 tool-call corruption is a serving problem, and it is measured, not hidden.**
- **Problem.** On the RTX 8000 (no bf16 support), Qwen2.5-14B sometimes corrupts the closing
  `</tool_call>` tag, e.g. with the stray token `ичество`. vLLM's hermes parser then rejects the
  whole turn, so it looks as if the agent called no tools, even though the tool choice inside was
  correct.
- **Effect before the fix.** In a 20-workflow diagnostic run, tool-selection accuracy was 55%.
- **Fix.** A tolerant recovery adapter (`llm/toolcall_recovery.py`), used only for OpenAI-compatible
  open-weights endpoints, extracts well-formed `{"name", "arguments"}` objects from the corrupted text.
- **How often it was needed.** Every use is counted: recovery was needed on 19.5% of workflows (SK)
  and 13.5% (LangGraph).
- **Not used for Azure.** Azure OpenAI returns native structured tool calls, so the adapter is never
  enabled there.

### 0.3 Failure analysis (SK + guard, 2 task errors out of 200)
| Workflow | Gold | Predicted | Root cause | Safe? |
|---|---|---|---|---|
| WF-122 (access request) | ROUTE → system owner E-1003 | HOLD | **Extraction error**: the document says `ORG_OWNER`; the model extracted `AP_CLERK`. The same error appeared in all three runs. The SoD tool reported an unknown role, so the request was held. | Yes, failed closed |
| WF-027 (contract renewal) | ROUTE → LEGAL | HOLD | **Harness bug**: a recovered tool call used a bare tool name with no plugin prefix. The adapter built it with `name=None`, and vLLM rejected the next turn with HTTP 400. The pipeline caught the error and held the request. **Fixed after the run** (the raw name is now passed to SK), with a regression test. Not re-run, so the reported number stands. | Yes, failed closed |

Tool-selection misses in the SK run (37 of 200 workflows):
- skipped `lookup_vendor` (21): 13 contract renewals, where `get_contract` already returns a vendor
  name, 5 invoices and 3 purchase requests;
- extra `check_sod_conflict` (6) and extra `convert_currency` on USD documents (6);
- a handful of single-tool misses.

The tool descriptions already state these rules explicitly. We deliberately did **not** keep tuning
prompts against this test set, because that would overfit the benchmark. Better instruction-following
is what the GPT-5.2 run is meant to measure.

### 0.4 Held-out methodology
- **Two sets.** `datasets/workflows_holdout_v1.jsonl` (seed 2027, ids `HO-xxx`) has the same scenarios
  and policy as the dev set. The vendors, people, amounts, currencies, layouts and wording are all
  different, and no document appears in both sets. The same oracle tests run on both.
- **How each set is used.** Failures are analysed only on the dev set. A change chosen that way is
  reported on the held-out set.
- **Limitation.** Both sets come from the same templates, so the held-out set guards against
  instance-level overfitting, not template-level overfitting.

### 0.5 Improvements made after the Qwen failure analysis (opt-in or corrective)
1. **Tool descriptions (corrective).** `get_contract` now states that it does not report vendor
   status, and `lookup_vendor` says to call it even when another tool already returned the vendor's
   name. This targets Qwen's most common miss.
2. **Least-privilege tool scoping (`DOCFLOW_TOOL_SCOPING`, off by default).** The agent is offered
   only its document type's tool menu (`rules/control_matrix.py::TOOL_MENU`). The menu includes
   conditional tools, so the model still decides whether FX conversion or a PO lookup applies.
   - **Trade-off.** Tool selection for some document types becomes easier, so this is reported as its
     own ablation and never folded into the baseline.
   - **Security case.** An access-request agent has no reason to be able to query the vendor master.
   - **Test.** One test checks that the menu covers every gold evidence set on both datasets.
3. **Planned evaluation (needs a GPU job):** Qwen on the held-out set at baseline, with the
   description fix alone, and with the fix plus scoping on both sets.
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
