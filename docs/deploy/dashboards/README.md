# Langfuse dashboards

Screenshots of these dashboards go in this folder. Each dashboard is built in Langfuse's UI: **Dashboards → New dashboard → Add widget**. Build it once in the **production** project, and the same in **staging** if wanted.

## What the traces carry

All of this comes from `api/tracing.py`.

- **Trace name:** `POST /ask` or `ws message`. There is one trace per request, and its ID is the request's `trace_id`.
- **Trace metadata.** Use these in a widget's **Where** filter. Langfuse doesn't allow metadata in **Group by**.

  | Key | Meaning |
  |---|---|
  | `mode` | `mock` or `real` |
  | `mode_requested` | the mode the caller asked for |
  | `fallback_to_mock` | real was asked for, mock answered |
  | `status` | `answered`, `refused_ungrounded`, `blocked_injection` or `rejected_budget` |
  | `refused` | an "I don't know" refusal |
  | `injection_detected` | the injection guardrail blocked the request |
  | `escalated` | the answer escalated to a human |
  | `intent` | what the request was about |
  | `tokens` | tokens used |
  | `latency_ms` | time to answer |
  | `actual_cost_usd` | always 0 (Groq free tier) |

- **Tags:** `mode:mock` or `mode:real`, `status:<status>`, and `fallback`.
- **Environment and release:** `environment` is `staging` or `production`; `release` is the git SHA.
- **Observations, named by stage:**
  - guardrails: `pii_masking`, `injection_detection`, `token_budget`, `groundedness_check`;
  - `memory`;
  - the crew: `crewai`, then `agent: Retrieval Agent`, `agent: Lookup Agent` and `agent: Response Composer`;
  - tools: `tool: rag_lookup`, `tool: check_order_status`;
  - retrieval: `retrieval` (metadata `cache_hit`), `vector_search`;
  - review: `autogen_review`;
  - every LLM call: `llm: <model>`. These are generations with token usage. Real calls also carry the **estimated** cost at Groq's paid rates; mock calls are $0.

## Widgets

The figures behind these come from sampled traffic: mock requests are traced at 25%, real ones always. Each widget shows a pattern, not a count of every request.

| # | Widget | View | Measure | Filter / group | Chart |
|---|---|---|---|---|---|
| 1 | Request volume | Traces | Count | group by trace name; one query per `metadata.mode` | Bars over time |
| 2 | Latency per stage | Observations | p50 and p95 latency (median and 95th percentile; percentiles are on the dashboard if the widget offers them, otherwise use average) | group by observation name | Table |
| 3 | End-to-end latency | Traces | p50, p95 latency | one query per `metadata.mode` | Line |
| 4 | Tokens per request | Observations (generations) | Sum of total tokens ÷ trace count (formula) | `metadata.mode` = real, then = mock | Big number + line |
| 5 | Estimated cost per real request | Observations (generations) | Sum of total cost ÷ trace count (formula) | `metadata.mode` = real | Big number |
| 6 | Error and fallback rate | Traces | count with `metadata.fallback_to_mock` = true, and observations with `level` = ERROR, each ÷ all traces | — | Line |
| 7 | Refusals ("I don't know") | Traces | Count | `metadata.status` = refused_ungrounded | Bars over time |
| 8 | Injection detections | Traces | Count | `metadata.injection_detected` = true | Bars over time |
| 9 | Escalations | Traces | Count | `metadata.escalated` = true | Bars over time |
| 10 | Answer-cache hit rate | Observations | count of `retrieval` with `metadata.cache_hit` = true ÷ all `retrieval` | name = retrieval | Big number |

## Screenshots to add here

- `overview.png`: the whole production dashboard.
- `trace.png`: one production trace opened, showing the span tree.
- `latency_per_stage.png`: widget 2.

Take them once production has a day or two of traffic: the hourly uptime canary plus visits.
