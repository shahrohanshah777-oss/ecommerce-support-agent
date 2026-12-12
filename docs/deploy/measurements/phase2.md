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

## Not tested yet

- **A real-mode answer through the per-request path** (`"mode": "real"` with `REAL_MODE_AVAILABLE=true`). The unit tests cover the guard and the fallback with a stand-in for the LLM. A live run spends quota, so it needs Rohan's approval.
- **Which X-Forwarded-For entry Render's proxy appends.** This will be checked on the staging service in Phase 3.
