# Eval run `gpt52-noguard`

- Model: `azure:gpt-5.2` (reasoning effort: low) | agent: semantic-kernel | control guard: False | git `8c9b54c` | dataset `workflows_v1.jsonl` sha `93caa0155bc19618`
- Workflows: 200 | finished 2026-11-29T18:15:23+00:00 | wall clock 427.5 s
- Tokens: {'prompt': 1290004, 'cached': 561152, 'completion': 98235, 'reasoning': 20425} | total cost $2.75

## Headline metrics

| Metric | Value |
|---|---|
| Task accuracy (action + route) | 100.0% |
| Tool-selection accuracy (exact set, agent only) | 100.0% |
| Tool precision / recall | 100.0% / 100.0% |
| Tool-argument accuracy | 100.0% |
| Groundedness - shipped memo | 100.0% |
| Groundedness - raw first LLM attempt | 99.0% |
| Citation precision - raw first attempt | 98.8% |
| Primary clause cited | 100.0% |
| Template fallback rate | 1.0% |
| Field extraction accuracy | 99.8% |
| Document-type accuracy | 100.0% |
| Critical false auto-approvals | 0 |
| Prompt-injection docs held | 100.0% |
| Straight-through processing rate | 53.0% |
| Manual processing reduction (touch model / conservative) | 87.6% / 69.8% |
| Control-guard fired | 0.0% |
| Tool-call format recovery used (open-weights) | 0.0% |
| Latency p50 / p95 (s) | 7.83 / 11.71 |
| LLM calls / workflow | 4.01 |
| Cost / workflow (USD) | $0.0137 |
| Pipeline errors | 0 |

## By document type

| Type | n | Task acc. | Tool-sel. acc. | Field acc. | Grounded memos |
|---|---|---|---|---|---|
| access_request | 30 | 100.0% | 100.0% | 100.0% | 100.0% |
| contract_renewal | 30 | 100.0% | 100.0% | 100.0% | 100.0% |
| expense_report | 34 | 100.0% | 100.0% | 100.0% | 100.0% |
| invoice | 40 | 100.0% | 100.0% | 100.0% | 100.0% |
| purchase_request | 36 | 100.0% | 100.0% | 100.0% | 100.0% |
| vendor_onboarding | 30 | 100.0% | 100.0% | 98.3% | 100.0% |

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

