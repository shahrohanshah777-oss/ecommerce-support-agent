# Langfuse dashboards

The production dashboard is built from a file: `deploy/dashboards/production.json`, by the manual **dashboards** workflow (Actions → dashboards → Run workflow):

- **verify** (read-only) prints each widget's numbers for the last 7 days, so a filter that matches nothing shows up first;
- **apply** deletes the dashboard of the same name and builds it again from the file.

To change a widget, edit the file in a PR and run **apply** after the merge; changes made in Langfuse's UI are overwritten on the next run. The script and its limits are described in `deploy/dashboards/apply.py`. Screenshots go in this folder.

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

- **Tags:** `mode:mock` or `mode:real`, `status:<status>`, and `fallback`. They are on the request span only: a filter on tags doesn't match child spans such as LLM calls (found by the `verify` run on 2026-12-18).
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

All widgets show the **production** environment. Mock requests are traced at 25%, real ones always, so counts show a pattern, not every request. Langfuse's API builds only single-query widgets, so per-request figures are shown as totals: divide by **Real-mode requests**.

| Row | Widget | What it counts | Chart |
|---|---|---|---|
| 1 | Requests (traced) | request spans | number |
| 1 | Real-mode requests | request spans tagged `mode:real` | number |
| 1 | Tokens used in real mode | total tokens of `llm: openai/gpt-oss-120b` spans (mock LLM spans are named `llm: mock-*`) | number |
| 1 | Estimated cost of real mode | total **estimated** cost of those spans at Groq's paid rates (actual: $0) | number |
| 2 | Requests over time | request spans, by trace name | bars over time |
| 2 | Requests by mode and status | request spans, by tag (`mode:*`, `status:*`, `fallback`) | pie |
| 3 | Latency per stage, p50 and p95 | every span, by name; `POST /ask` is end to end | table |
| 3 | End-to-end latency, p95 | request spans | line over time |
| 4 | Refusals ("I don't know") | tag `status:refused_ungrounded` | bars over time |
| 4 | Prompt injections blocked | tag `status:blocked_injection` | bars over time |
| 4 | Escalations to a human | metadata `escalated` = true | bars over time |
| 5 | Fallbacks from real to mock | tag `fallback` | bars over time |
| 5 | Errors | spans at level `ERROR` | bars over time |
| 5 | Retrievals, Answer-cache hits | `retrieval` spans, and those with `cache_hit` = true | numbers |

## Screenshots to add here

- `overview.png`: the whole production dashboard.
- `trace.png`: one production trace opened, showing the span tree.
- `latency_per_stage.png`: widget 2.

Take them once production has a day or two of traffic: the hourly uptime canary plus visits.
