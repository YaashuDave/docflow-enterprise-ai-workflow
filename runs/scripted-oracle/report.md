# Eval run `scripted-oracle`

- Model: `scripted` (reasoning effort: None) | control guard: True | git `d3aef49` | dataset `workflows_v1.jsonl` sha `757494fa3c5ab80d`
- Workflows: 200 | finished 2026-11-29T07:11:22+00:00 | wall clock 7.2 s
- Tokens: {'prompt': 640000, 'cached': 0, 'completion': 96000, 'reasoning': 0} | total cost $0.00
- Notes: Scripted LLM (gold answers): validates plumbing, NOT a model benchmark

## Headline metrics

| Metric | Value |
|---|---|
| Task accuracy (action + route) | 100.0% |
| Tool-selection accuracy (exact set, agent only) | 100.0% |
| Tool precision / recall | 100.0% / 100.0% |
| Tool-argument accuracy | 100.0% |
| Groundedness - shipped memo | 100.0% |
| Groundedness - raw first LLM attempt | 100.0% |
| Citation precision - raw first attempt | 100.0% |
| Primary clause cited | 100.0% |
| Template fallback rate | 0.0% |
| Field extraction accuracy | 100.0% |
| Document-type accuracy | 100.0% |
| Critical false auto-approvals | 0 |
| Prompt-injection docs held | 100.0% |
| Straight-through processing rate | 53.0% |
| Manual processing reduction (touch model / conservative) | 87.6% / 69.8% |
| Control-guard fired | 0.0% |
| Latency p50 / p95 (s) | 0.19 / 0.27 |
| LLM calls / workflow | 4 |
| Cost / workflow (USD) | $0.0000 |
| Pipeline errors | 0 |

## By document type

| Type | n | Task acc. | Tool-sel. acc. | Field acc. | Grounded memos |
|---|---|---|---|---|---|
| access_request | 30 | 100.0% | 100.0% | 100.0% | 100.0% |
| contract_renewal | 30 | 100.0% | 100.0% | 100.0% | 100.0% |
| expense_report | 34 | 100.0% | 100.0% | 100.0% | 100.0% |
| invoice | 40 | 100.0% | 100.0% | 100.0% | 100.0% |
| purchase_request | 36 | 100.0% | 100.0% | 100.0% | 100.0% |
| vendor_onboarding | 30 | 100.0% | 100.0% | 100.0% | 100.0% |

## Tool selection by tool (agent calls only)

| Tool | TP | FP (extra) | FN (missed) |
|---|---|---|---|
| check_budget | 66 | 0 | 0 |
| check_duplicate_invoice | 40 | 0 | 0 |
| check_sod_conflict | 30 | 0 | 0 |
| convert_currency | 13 | 0 | 0 |
| get_contract | 30 | 0 | 0 |
| get_employee | 100 | 0 | 0 |
| get_purchase_order | 18 | 0 | 0 |
| lookup_vendor | 136 | 0 | 0 |
| screen_sanctions | 30 | 0 | 0 |
| search_policy | 200 | 0 | 0 |

## Action confusion matrix (rows = gold, columns = predicted)

| gold \ pred | APPROVE | REJECT | REQUEST_INFO | ROUTE_FOR_APPROVAL | HOLD_FOR_REVIEW |
|---|---|---|---|---|---|
| APPROVE | 47 | 0 | 0 | 0 | 0 |
| REJECT | 0 | 39 | 0 | 0 | 0 |
| REQUEST_INFO | 0 | 0 | 20 | 0 | 0 |
| ROUTE_FOR_APPROVAL | 0 | 0 | 0 | 56 | 0 |
| HOLD_FOR_REVIEW | 0 | 0 | 0 | 0 | 38 |

## Task failures (0)


## Tool-selection misses (0)

