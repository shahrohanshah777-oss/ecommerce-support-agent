# Phase 4 measurements: tracing, uptime, release history

All figures are measured. Raw outputs are in `phase4/`.

## Langfuse units per request (mock mode)

Langfuse's Hobby plan includes 50,000 units a month. "Each trace, observation, score, and facet result counts as one unit" (langfuse.com/pricing, checked 2026-12-14).

**Method:** the production app in-process, with the in-memory exporter (`phase4/count_units.py`, run 2026-12-14). Units are counted as 1 per trace plus 1 per span.

| Request | Status | Units |
|---|---|---|
| policy question, first time | answered | 21 |
| same question, answer cache hit | answered | 20 |
| order status (order tool) | answered | 23 |
| follow-up resolved by memory | answered | 23 |
| out of scope | answered | 21 |
| prompt injection | blocked_injection | 4 |

`phase4/span_tree_order_question.txt` shows one trace. It has:
- the request span;
- spans for PII masking, injection detection, the token budget and memory;
- the crew, with one span per agent and each agent's mock LLM calls and tools;
- retrieval, with vector search beneath it;
- the Autogen review, with its two model calls;
- the groundedness check.

**Not measured yet: units for a real-mode request.** Real CrewAI agents make a variable number of LLM calls. This gets measured once Langfuse keys exist, with one real request, which needs approval.

## Production cold start (uptime check)

The first manual run of `deploy/uptime_check.py` against production (2026-12-14 07:11 UTC, release `eb94cef`) found the service asleep:

| Measure | Result |
|---|---|
| time until `/health` answered (the cold start) | **97.8 s** |
| `/ready` | 98.1 s from the first try |
| canary question | 1,657 ms |

Raw result: `phase4/uptime_first_manual_check.json`. The hourly workflow records every check on the `uptime-log` branch.
