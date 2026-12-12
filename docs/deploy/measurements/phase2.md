# Phase 2 measurements: the hardened image under attack

Run `abuse-test.yml` (GitHub Actions run 48952225782, commit `046399c`, 2026-12-12) built the production image and ran `deploy/abuse_test.py` against it under Render's free limits (`--memory=512m --memory-swap=512m --cpus=0.1`). The script plays the host's proxy: it writes the X-Forwarded-For entry the proxy would append. The admin token was random for the run and passed to Docker by name. Raw output is in [`phase2/abuse/`](phase2/abuse/). Memory is in MiB.

## Every control, attacked

| Attack | Result |
|---|---|
| 12 `/ask` in under a minute from one client | 10 × 200, then 429 with `Retry-After` |
| The same, with a different forged first X-Forwarded-For entry each time | 10 × 200, then 429: forging doesn't help |
| 8 simultaneous `/ask` from 8 clients (the cap is 4 in progress) | 4 × 200, 4 × 503 |
| 20 KB body / chunked body without Content-Length | 413 / 411 |
| `/add-document`: no token, wrong token, right token, then 3 more wrong tokens and the right one | 401, 401, 200, 401, 401, 401, **429** (5 failures lock that client) |
| `"mode": "real"` while real mode is disabled | 200, `mode: mock`, note "real-LLM mode is not enabled on this server" |
| Security headers on `/version` | CSP, nosniff, frame denial, referrer policy, HSTS all present |
| WebSocket from another site's origin | handshake refused (403) |
| 4th WebSocket from one client (the cap is 3) | refused (403) |
| 11 WebSocket messages in a minute | 11th answered "too many messages" |
| 20 KB WebSocket message | connection closed by the server, code 1009 |
| The admin token in the container's log | not found |

## Sustained traffic

300 mock `/ask` requests ran sequentially, each from a different client with a new session, cycling through the 30 questions of both eval sets. All 300 returned 200, with no OOM. That's about 0.7 s per request, faster than the measured warm p50 (903 ms below) because each question repeats 10 times and later repeats are served from the answer cache.

| Requests | Container memory now | Container peak | Process RSS |
|---|---|---|---|
| ready (before any) | 335.0 | 368.9 | 416.0 |
| after the attacks | 362.3 | 368.9 | 444.7 |
| 25 | 407.6 | 422.7 | 490.2 |
| 100 | 414.0 | 424.0 | 496.2 |
| 200 | 422.3 | 435.8 | 504.7 |
| 300 | 425.1 | **439.5** | 507.6 |

- Memory rises quickly over the first 25 requests (more of the pipeline's code and data are touched), then slowly: about +11 MiB over the last 200 requests, and flat over the last 50.
- The peak, 439.5 MiB, is 72 MiB under the 512 MiB limit. That's close to the worst single run in Phase 1 (445 MiB).
- **Limits of this test:**
  - It used 300 requests and 300 sessions, below the 500-session cap, so the cap's eviction wasn't exercised here (a unit test covers it).
  - It used only 30 distinct questions, so the answer cache (512 entries) didn't fill.
  - Real traffic with many distinct questions and more sessions could use more memory. The uptime checks in Phase 4 and the host's metrics will show it.

## The usual footprint run on the same commit

`measure-footprint.yml`, run 48952225741 ([`phase2/footprint/`](phase2/footprint/)), production image:

| | Unconstrained | Render free limits |
|---|---|---|
| `docker run` → `/ready` | 3.7 s | 44.7 s |
| First `/ask` | 122 ms | 2,395 ms |
| Next 10: p50 / p95 | 92 / 97 ms | 903 / 997 ms |
| Container peak | 384 | 412 |
| OOM | no | no |

The rate limits don't affect this run: the harness now sends each request from its own client address, as Render's proxy would. The ONNX demo-equivalence job also passed on this commit: every transcript and eval result regenerated identically on Linux with the deployed settings.

## Real mode through the per-request path (live, 2 requests)

`measure-real-mode.yml`, run 48960105038 on commit e9f2a55 ([`phase2/real-mode-per-request/`](phase2/real-mode-per-request/)). This is the production image under Render's free limits (512 MB, 0.1 CPU), configured the way production will be: `MOCK_LLM=true` (default), `REAL_MODE_AVAILABLE=true`, `APP_ENV=staging`. Each `/ask` sent `"mode": "real"` from its own client address, 65 s apart. Approved by Rohan.

| | Request 1 | Request 2 |
|---|---|---|
| HTTP status | 200 | 200 |
| Mode that answered | **real** (`openai/gpt-oss-120b`) | **mock** (fallback) |
| Pipeline status, grounded | answered, grounded | answered |
| Latency | 13,764 ms | 15,799 ms (includes the failed real attempt) |
| Tokens charged by the guard | 13,204 (Groq-reported) | 0 |

- **Request 1 shows the per-request switch works end to end.** A process whose default is mock answered with the real model when asked to.
- **Request 2 shows the fallback working on a real provider error.**
  - Groq answered 429: the organisation had used 199,616 of its 200,000 tokens per day.
  - The service answered in mock, and the log entry for request 2 gives the reason: "LLM did not answer (rate limited; real mode paused for 803 s)".
  - The guard took the pause from Groq's `retry-after`: `/limits` afterwards showed `cooldown_s: 801`.
  - The response's `mode`/`mode_note` for request 2 were not kept by this version of the harness, which recorded only latency for later requests. It now keeps them (`warm_ask.detail`).
- **The guard's ledger:** `/limits` showed 40,000 tokens left before the run and 26,796 after, with 1 real answer.
- **Memory:** peak 390.3 MiB after both requests, under 512, with no OOM.
- **Startup:** `docker run` → `/ready` took 74.4 s here, against 44.7 s for the mock footprint run and 46.5 s for Phase 1's real-mode run. Startup under 0.1 CPU varies a lot between runner machines; Phase 3's deploy check must allow for it.
- **The provider's error text names the Groq organisation ID.** It is not a secret, but it was redacted from the saved log tail, and the harness now redacts it automatically. It does appear in this run's Actions log ("Print results" step).

What this changes:

1. **Something else used about 186,000 tokens of the organisation's daily quota.** Groq's count was 199,616 at 09:57 UTC. This repository's workflows made only 3 real requests in the previous 24 hours: 2 in run 48942629231, and request 1 here. The rest came from outside these workflows: the same organisation used elsewhere. The release eval (about 140,000 tokens) only fits if the organisation's quota is otherwise idle.
2. **Groq's daily limit is a rolling window.** It is not reset at midnight: the 429 said "try again in 13m23s" at 09:57 UTC. Groq sends no tokens-per-day header, so remaining daily quota can't be read before a run. Phase 3's quota check has to be designed around that.
3. **One real answer cost 13,204 tokens,** about twice the README's 4,000–6,800. It is one request, so this is not a new average. But at that size, the 40,000-token demo budget allows about 3 real answers a day, not 6–10.
   - The guard reserves 8,500 tokens before a real answer and charges the reported usage afterwards.
   - Because only one real answer runs at a time, it can exceed its budget by at most one request's overrun.

## Not tested yet

- **Which X-Forwarded-For entry Render's proxy appends.** This will be checked on the staging service in Phase 3.
