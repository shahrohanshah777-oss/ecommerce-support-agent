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

## Langfuse units per request (real mode, production)

**Method:** one real-mode question sent to production on 2026-12-18 at about 11:17 UTC (release `298e079`, approved by Rohan): "Where is my order NYK-1027?". Its trace was exported from Langfuse's production project as JSON; the span tree is in `phase4/span_tree_real_request.txt`.

| Measure | Result |
|---|---|
| observations (spans) | 21, including the request span |
| scores | 0 |
| **Langfuse units** (1 trace + 21 observations) | **22** |
| LLM calls (generations) | 6: one per CrewAI agent, one inside retrieval, two in the Autogen review |
| tokens | 5,910 (3,959 in, 1,951 out) |
| time inside the app | 10.7 s (the request took 93 s in total because the service was waking from sleep) |
| actual cost | $0 (Groq free tier) |
| **estimated cost at Groq's paid rates** | **$0.0027** ($0.33 in / $0.71 out per million tokens, checked 2026-12-14) |

The Response Composer's call is the largest: 2,849 of the 5,910 tokens and 2.0 s.

**Privacy check of the exported trace:** the only text is the masked query on the request span; no answer, retrieved text or order record (the order's value and status don't appear), no key, and the session ID is a hash.

This request took the same number of units as a mock one (20–23), because mock mode runs the same stages with a scripted LLM. The number of LLM calls in real mode can vary with what the agents decide, so 22 is one measurement, not a fixed value.

## Production cold start (uptime check)

The first manual run of `deploy/uptime_check.py` against production (2026-12-14 07:11 UTC, release `eb94cef`) found the service asleep:

| Measure | Result |
|---|---|
| time until `/health` answered (the cold start) | **97.8 s** |
| `/ready` | 98.1 s from the first try |
| canary question | 1,657 ms |

Raw result: `phase4/uptime_first_manual_check.json`. The hourly workflow records every check on the `uptime-log` branch.

## How often the hourly uptime check actually runs

`uptime.yml` is scheduled every hour at minute 17 and has been on `main` since 2026-12-14 07:17 UTC. Counted from GitHub's run list on 2026-12-18 (`gh run list --workflow uptime.yml --event schedule`):

| Period | Scheduled | Ran |
|---|---|---|
| 2026-12-14 07:17 to 2026-12-18 ~12:00 UTC (about 100 hours) | about 100 | **10** |
| per day (15–18 December) | 24 | 1, 3, 4, 2 |

GitHub's docs say scheduled runs can be delayed under high load and some queued jobs may be dropped. On this repository most were dropped. When a check does run it works: on 2026-12-16 at 14:26 UTC it found `/health` not answering within 250 s, opened issue #11, and closed it at 22:40 UTC when production passed again.

## Memory with tracing on (attack test, Render's free limits)

Run 49236334623 (commit `cebbc04`) is the Phase 2 attack test with **every request traced**: `TRACE_SAMPLE_MOCK=1`, the worst case. Spans went to a local OTLP receiver standing in for Langfuse, under Render's limits of 512 MB and 0.1 CPU. Raw result: `phase4/abuse-tracing-on/` (log tail removed).

| Measure | Result |
|---|---|
| requests traced | 326 |
| export batches received | 71 |
| failed exports | 0 |
| peak container memory (cgroup) | **399.5 MiB** of 512 |
| memory after 300 sustained requests | 366 MiB, flat |
| checks | 15/15 passed, including "exported spans hold no admin token and no raw phone number" |

For comparison, the same test with tracing off peaked at 415–462 MiB across six runs (runs 48960614665 to 49233929878, including a re-run of the same commit at 462.2 and 421.6). So the run-to-run spread is wider than any cost of tracing, and tracing adds no measurable memory.
