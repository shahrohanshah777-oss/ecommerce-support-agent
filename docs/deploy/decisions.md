# Deployment decisions log

One entry per decision: date, what was decided, why. Proposals are marked with the date Rohan approved them. Numbers come from [`measurements/`](measurements/) or [`free_tier_limits.md`](free_tier_limits.md).

## 2026-12-11: Phase 0

### Made (routine)

- **Measure on a GitHub Actions Linux runner, not locally.** Docker isn't installed on the development laptop, and the deploy target is Linux anyway. `measure-footprint.yml` builds the candidate images and measures them with Docker resource limits that mimic the host.
- **ONNX model file: the official full-precision `onnx/model.onnx`** from the same pinned revision (`1110a243…`) the app's torch weights come from. The optimised (`model_O1`–`O4`) and quantised variants were not used, because they change the numbers and the goal is identical retrieval.
- **Pin the embedding model revision** (`1110a243fdf4706b3f48f1d95db1a4f5529b4d41`, today's `main`), so a future upstream change can't silently alter retrieval in a rebuilt image.
- **Deploy by digest through Render's deploy hook (`imgURL=…@sha256:…`), not the REST API.** The hook needs no API key, so there's one fewer secret. Render's `PATCH /services` endpoint lists a 402 "payment information" response, which we avoid. The deploy is confirmed by polling the app's own `/version` until it reports the expected **git SHA**. *Corrected in Phase 1:* this originally said "digest", but a container can't know its own image digest and Render exposes none. Each commit is built exactly once and its SHA → digest mapping is recorded at build time, so the SHA identifies the digest.
- **Rollback redeploys a recorded digest through the same hook.** It doesn't use Render's dashboard rollback, which on the free tier only reaches "the two most recent previous deploys".

### Approved by Rohan on 2026-12-11 (proposed the same day)

**P1. Host: Render free web service.**
It's the only verified no-card option that runs a prebuilt image by digest, can be deployed from CI (deploy hook), supports WebSockets, and has enough RAM.
- Railway Free (0.5 GB) is the fallback, but its image deploys and API weren't confirmed.
- SnapDeploy can't be woken by CI or uptime checks and has no WebSockets on free.
- Zeabur has no webhooks or API on free.
- Back4App gives only 256 MB.
- Koyeb and Fly.io need a card. Hugging Face Docker Spaces need PRO.

Accepted costs: it sleeps after 15 minutes idle (about one minute to wake, plus the app's 33.5 s measured start at 0.1 CPU); one instance; restarts at any time; Render says free instances are not for production. Whether signup asks for a card was not confirmed by the docs. **Update 2026-12-11:** Rohan created the account with no card requested.

**P2. Deployed image: torch-free embeddings, NLI off.**
The image as it is today is OOM-killed under 512 MiB on its second request. The torch-free variant peaks at 362 MiB (cgroup) or 451 MiB (process RSS). The ONNX embedder gives identical retrieval and generation on all 65 queries (both OSes).

Implementation (Phase 1), additive with defaults that keep today's behaviour:
- `EMBEDDING_BACKEND=sentence-transformers` stays the default, so dev, tests and transcripts are unchanged. The production image sets `onnx`.
- `NLI_ADVISORY=true` stays the default. The image sets `false`, and real-mode responses then record "NLI not run" instead of advisory scores.

This needs **two small edits to existing code**, both unavoidable to keep torch out of the image:
- `rag/index.py` must import `sentence_transformers` inside `get_embedder()` instead of at module top.
- The NLI call must be skippable.

Tests and transcripts will be shown unchanged. Before adoption, Phase 1 reruns the retrieval eval, the IDK calibration and both eval sets with `onnx` and diffs them against the committed results.

**P3. Staging: a hosted Render service, plus an ephemeral container for the real-LLM eval.**
- **Hosted staging** is a second free Render service from the same image digest. It has the same 512 MiB / 0.1 CPU limits as production, so memory or startup regressions show up there first. Main-branch deploys go there and are smoke-tested.
- **The release real-LLM eval runs the same digest in a `docker run` container on the CI runner.** The eval harness needs internal evidence (retrieved text, dataset records) that the public API deliberately doesn't return, and 0.1 CPU would add nothing but time.

Free-tier cost of two services: both sleep when idle, and the 750 instance-hours are shared per workspace. Staging is awake only around deploys.

Trade-off: the eval exercises the digest, not the staging URL. The smoke tests cover the hosted staging service.

**P4. Production default mode: mock.**
Mock answers in about 3.3 s at 0.1 CPU (p50). Real mode is available per request under the quota guard, and every response says which mode answered.

**P5. Real-LLM quota arithmetic (gpt-oss-120b; Groq free tier 200,000 tokens per model per day, confirmed on the account's limits page on 2026-12-11).**

| Item | Tokens/day |
|---|---|
| Groq daily limit | 200,000 |
| One full release eval (measured, README) | ~140,000 |
| Safety margin (run-to-run variation; 1 eval ≠ exactly 140k) | 20,000 |
| **Real-mode demo budget** = 200,000 − 140,000 − 20,000 | **40,000** |

At 3,978–6,752 tokens per real request (README), that's about **6–10 real answers a day**. After that, requests fall back to mock and say so. At most one real eval per day. Alternative, not recommended: send demo traffic to gpt-oss-20b, which has its own 200k quota. That frees the eval completely, but the demo would then run a different model from the one the release gate measures.

## 2026-12-11: Phase 1 (production container)

- **The deployed entry point wraps the original app instead of editing it.** `api/production.py` imports the unchanged `api.main.app`, validates the configuration first, and adds `/ready` and `/version`. `uvicorn api.production:app` is the image's command; demos and tests keep using `api.main`.
- **Configuration is validated with pydantic-settings** (`api/settings.py`). Behaviour still comes from `config.py`, which reads the same variables. The settings layer adds strict checks:
  - `MOCK_LLM` must be exactly `true` or `false`. `config.py` treats anything else as real mode, so a typo like `yes` would silently call the paid-tier API;
  - real mode needs its key; `ADMIN_TOKEN` must be at least 32 characters; Langfuse keys come in pairs;
  - staging and production must use the ONNX backend.

  Error messages name the variable but never echo its value (`hide_input_in_errors`, plus our own formatting), so a mistyped secret can't land in host logs.
- **Three existing files changed, all behaviour-preserving by default:**
  - `rag/index.py`: `sentence_transformers` is imported lazily, and an `EMBEDDING_BACKEND` switch is added;
  - `guardrails.py`: `NLI_ADVISORY=false` skips the NLI model but keeps the numbers check. A check that *requires* entailment fails closed;
  - `llm/providers.py`: `LLM_TIMEOUT_S` is passed to the three clients only when set.

  `config.py` gains the matching variables with today's defaults. Evidence: the full test suite, and `deploy/check_transcripts.py` after `run_all_demos.py`, both with default settings and with the deployed ONNX settings.
- **Transcript comparison masks only what changes by design:** the `# Generated:` timestamp in every transcript, random trace IDs, the demo server's loopback port, and millisecond timings (`deploy/check_transcripts.py`). A planted one-word change was caught.
- **Logs go to stdout via `NYKAA_REQUEST_LOG=/dev/stdout`.** That's the existing override, so no logging code changed. Uvicorn's own access log is off, so each request appears once, as masked JSON with its `trace_id`.
- **Readiness warms the model up.** At startup a background thread loads the embedding model and opens the index; `/ready` returns 503 until that's done. **Render's health check path will be `/ready`** (it was found unset on 2026-12-30 and set then; see the entry of that date), so a new deploy takes traffic only once it can answer, and a deploy whose model fails to load never goes live. `/health` stays the plain liveness check.
- **Image layout:**
  - builder and runtime stages, base image pinned by digest;
  - dependencies in `/opt/venv` from `deploy/requirements-deploy.txt` (same pins as `requirements.txt` minus `sentence-transformers` and `pytest`; a test guards drift) plus `deploy/constraints-deploy.txt` (the measured Linux freeze);
  - only application directories copied (no tests, demos, transcripts or docs);
  - model and index baked in, non-root user (uid 10001), `HF_HUB_OFFLINE=1`.
- **Uvicorn settings:**
  - 1 worker (memory);
  - `--proxy-headers --forwarded-allow-ips='*'`: the client IP is needed for per-IP rate limits, and the container is reachable only through the host's proxy. **Corrected in Phase 2:** uvicorn then uses the client-writable first entry, so the limits don't rely on it (see below);
  - `--timeout-graceful-shutdown 25`;
  - port from `$PORT`, which Render sets.
- **Real-mode timeouts in the image:** `LLM_MAX_RETRIES=2`, `LLM_TIMEOUT_S=60` (the laptop default stays 8 retries and SDK timeouts). One request can't hold a worker thread for many minutes; Phase 2's quota guard decides what happens on 429s.
- **onnxruntime in the image: `ONNX_THREADS=1`, `ONNX_MEM_ARENA=false`.** With 0.1 CPU, more threads only contend for the same CPU quota. Turning the memory arena off is meant to cut the embedder's +155 MiB (Phase 0); whether it does is measured in `measurements/phase1.md`. Equivalence is checked with exactly these settings.

## 2026-12-12: Phase 2 (hardening for the public internet)

### Approved by Rohan on 2026-12-12

**Real-mode quota guard: an in-memory budget plus per-client caps.** The daily budget (40,000 tokens, P5) is counted inside the app.
- Groq's response headers report tokens per *minute* and requests per *day*, never tokens per day, and Groq has no usage API (rate-limits page, read 2026-12-12). So the count can't be read back from Groq.
- Render's free instance forgets the count when it sleeps after 15 idle minutes or restarts. Someone could use the budget, wait, and use it again.
- Accepted, with these limits:
  - 2 real answers per client per day;
  - one real answer at a time;
  - a real answer starts only if a worst-case one (`TOKEN_BUDGET` = 8,500 tokens) still fits;
  - after a 429, real mode pauses for Groq's `retry-after` (60 s if the header is missing).
- Worst case: Groq's own daily limit runs out, the release eval (Phase 3) finds no quota and **fails closed**, and a release waits a day. Nothing unsafe ships.
- Rejected alternatives:
  - demo traffic on gpt-oss-20b (a different model from the one the gate measures);
  - an access code for real mode (casual visitors couldn't try it);
  - an external counter store (a new account, secret and network dependency).

### Made (routine)

- **The production app is built from `api/main.py`'s pieces, not by modifying `api.main.app`.** Phase 1 added `/ready` and `/version` to the original app object itself. Now `api/production.py` builds its own FastAPI app:
  - it reuses the original routes (`/health`) and the original request-logging middleware unchanged;
  - it adds hardened `/ask`, `/add-document` and `/ws/chat/{id}`, which call the same `pipeline.handle`, `to_response` and `add_document`.

  Tests or demos that import `api.main` see exactly the old app, even in the same process.
- **Per-request mode uses a context variable behind `config.MOCK_LLM`.**
  - Every LLM call site reads `config.MOCK_LLM` when it runs. `api/hardening.py` swaps the `config` module's class for a subclass whose `MOCK_LLM` property reads a context variable. Python documents this under "Customizing module attribute access".
  - A real-mode request sets the variable only for itself. CrewAI copies the context wherever it switches threads (checked in its source: `task.py`, `agent/core.py`, `agents/agent_executor.py`), and asyncio tasks copy it too.
  - Any code path that misses it sees the process default, which is mock in the image. So a mix-up can only fall back to mock; it can never spend quota on a mock request.
  - Assignments to `config.MOCK_LLM` (tests) still set the process default.
  - Rejected: a global lock that switches the whole process between modes. A real answer takes 6 to 60 s, and every mock request would wait behind it.
- **The answer cache is keyed by mode.** `rag/generate.py` caches answers by query only. Without a mode in the key, a cached mock answer would be returned for a real-mode request. The production layer wraps the same bounded cache (`rag/cache.py` is unchanged) and prefixes every key with the mode.
- **Client identity: the X-Forwarded-For entry the proxy appended.**
  - Render's docs don't say which client-IP headers its proxy sets (web services, FAQ, free and WebSocket pages, read 2026-12-12).
  - Uvicorn with `--forwarded-allow-ips='*'` takes the **first** X-Forwarded-For entry (checked in uvicorn 0.54.0's source). The client can write that entry, so the Phase 1 note that this was "safe" was wrong for rate limiting.
  - The limits use the entry `TRUSTED_PROXY_HOPS` (1 in the image) places from the end, which only the proxy writes. If Render has more than one proxy layer, that entry would be a proxy's address. The limits would then be shared and stricter, never bypassable.
  - **Phase 3 checks the real header on staging.**
  - Logs carry a per-process HMAC pseudonym of the IP (`client`), never the IP.
- **Limits (environment variables; defaults in `api/settings.py`):**
  - per client: 10 `/ask` per minute, 10 WebSocket messages per minute, 3 WebSocket connections;
  - at most 4 answers in progress in all, HTTP and WebSocket together. Beyond that it's 503 with `Retry-After: 5` rather than a queue: at 0.1 CPU a queue only makes every request slow, and in-flight requests hold memory;
  - 16 KiB request body. A POST without Content-Length (chunked) is refused with 411, because uvicorn stops reading at Content-Length, which makes the declared length the real ceiling;
  - 16 KiB WebSocket messages, enforced by uvicorn's `--ws-max-size` (close code 1009);
  - WebSockets: 20 connections in all, a 5-minute idle limit and a 15-minute lifetime.
- **Session memory is bounded.** Sessions live in `memory._SESSIONS`, one per `session_id`, so random session IDs would grow memory without limit. The production layer keeps at most 500 sessions (oldest dropped first) and 20 messages per session. `memory.py` is unchanged.
- **`/add-document` in staging and production:**
  - without `ADMIN_TOKEN` it's disabled (403);
  - with one, it needs `Authorization: Bearer <token>`, compared in constant time;
  - 5 failures per client per 5 minutes lock that client out (429), even with the right token;
  - every use and refusal is logged (`admin_add_document`), and the token is never logged.

  Note: documents added on Render live only until the instance restarts (no persistent disk on the free tier).
- **WebSockets accept only the service's own origin** (or `ALLOWED_ORIGINS`). Browsers open WebSockets from any site, and CORS doesn't apply to them. Clients without an Origin header (non-browser) are allowed, but they're rate-limited like everyone else.
- **CORS:** `CORSMiddleware` with no allowed origins by default. The chat page (Phase 6) is served from the same origin and needs none.
- **Security headers on every response:**
  - `Content-Security-Policy`: `default-src 'self'`, no framing. `/docs` and `/redoc` get a policy that allows jsDelivr, where FastAPI's Swagger UI and ReDoc load from;
  - `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cross-Origin-Opener-Policy`, `Permissions-Policy`;
  - `Strict-Transport-Security` in staging and production.
- **Real mode is off in the image (`REAL_MODE_AVAILABLE=false`).** The production service turns it on in Phase 3. Staging leaves it off, because it shares the Groq organisation's quota (Groq's limits apply per organisation).
- **`GET /limits`** reports the limits and today's real-mode quota (tokens left, answers left for the caller), for the chat page's note in Phase 6.

## 2026-12-12: Phase 3 (CI/CD with eval-gated releases)

### Made (routine)

- **The PR gate is two workflows:** `ci.yml` (new) and `tests.yml` (extended, not replaced). `tests.yml` keeps running the test suite and every demo in the original environment (torch). It now also runs `deploy/check_transcripts.py`, so a PR that changes any transcript or committed eval result fails. Before, the demos were regenerated but never compared.
- **The mock eval gate runs inside the image the PR builds,** not in a developer environment, so it scores what would ship: ONNX embeddings and the deployed pins.
  - The gate's code and baseline are mounted read-only from the PR's checkout; nothing is added to the image.
  - The committed results (`eval/results_testset.json`, `eval/results_v2_after.json`) come from the torch environment. Phase 1's equivalence job showed the ONNX image reproduces them exactly, so the baseline is those results.
  - A test checks that `deploy/eval_gate/baseline_mock.json` equals them.
- **The gate compares every score, not just the averages.** It checks the 4 averages of each set and the 4 scores of every query (30 queries), plus the query text.
  - Mock mode is deterministic, so any difference is real.
  - A drop fails.
  - An improvement also fails until the baseline is updated in the same PR (`python -m deploy.eval_gate.mock_gate --from-results --write deploy/eval_gate/baseline_mock.json`, after regenerating the results). Otherwise the baseline would drift below the code, and a later regression back to the old score would pass.
  - A reworded or removed query fails, so the test set can't be made easier unnoticed.
- **Lint: ruff 0.17.7, rule set pinned in `ruff.toml`** (pyflakes and pycodestyle's error-level checks).
  - Ruff 0.17's own defaults flag 122 issues, almost all style (import order, typing syntax).
  - Fixing those would mean editing the original code. Leaving the defaults unpinned would also change what the gate means at each ruff upgrade.
  - The one real finding is an f-string without placeholders in an original demo, harmless and in a file whose output is a committed transcript. It is ignored for that file only.
- **Scanners are release binaries checked against SHA-256 sums pinned in the workflow** (Trivy 0.77.0, gitleaks 8.30.1), not third-party actions.
  - A tag can be moved to different code; a checksum can't.
  - Both sums were taken from the projects' own release checksum files on 2026-12-12.
  - `gitleaks-action@v2` stopped working on 2026-09-16, according to its README.
- **gitleaks scans the whole history** with `--redact`, so a finding shows where, never the secret. A local run on 2026-12-12 found no leaks in 33 commits.
- **pip-audit audits the image's own `pip freeze`**, the exact versions that ship, with `--no-deps --disable-pip`.
  - pip-audit reports no severity, so it fails on any known vulnerability. That is stricter than "high or critical".
  - The original `requirements.txt` (torch environment) doesn't ship and isn't audited.
- **Trivy: HIGH and CRITICAL fail, but only when a fixed version exists (`--ignore-unfixed`).**
  - An unfixed OS-package finding can't be acted on by an upgrade. It arrives with the pinned base image, and moving the base image's digest is how it gets fixed.
  - Unfixed Python findings are still caught by pip-audit.
  - Trivy runs with `--scanners vuln`; secrets are gitleaks' job.
- **Accepted findings: `deploy/security/allowlist.toml`.**
  - Each entry has every ID of the advisory, the package and version, a reason a reviewer can check, and a review date.
  - After the review date the pipeline fails until someone re-checks the entry.
  - The pipeline warns when the image's version of an allow-listed package changes.
  - The first 8 entries:
    - chromadb 1.5.9: 4 advisories, all in Chroma's HTTP server and its auth, which the app doesn't run. It uses an in-process `PersistentClient`.
    - orjson 3.13.0: 4 advisories. The app never calls orjson. chromadb imports it only in its HTTP client and server modules, and langsmith tracing isn't configured.
    - Neither package has a fixed release (both are the latest on PyPI, checked 2026-12-12). Review by 2027-01-31.
- **The summary** (eval table, image size, scan results) goes to the run page and to one PR comment, which is updated on each push. Only that job has `pull-requests: write`; all others have `contents: read`.
- **The runtime image installs Debian's security updates (`apt-get upgrade`) at build time.**
  - The first CI run found 9 HIGH CVEs with Debian fixes: glibc, OpenSSL and zstd.
  - The pinned `python:3.12-slim` digest was already the newest on Docker Hub (updated 2026-11-28), so bumping the digest couldn't fix them.
  - The base digest still pins Python and the Debian release. The upgrade only adds security updates.
  - An image is built once per commit and deployed by digest, so the upgrade doesn't make deployments drift. Two builds of the same commit on different days may differ, which is why we never rebuild to deploy.
  - The eval gate runs inside the upgraded image, so a library update that changed answers would be caught.
- **Repository settings, approved by Rohan on 2026-12-12 and applied with `gh`:**
  - **`main` is protected:**
    - changes only through pull requests;
    - required checks `lint`, `secrets`, `image` (ci.yml) and `test` (tests.yml), pinned to the GitHub Actions app so nothing else can post a passing status;
    - the rules apply to admins too;
    - no force pushes or deletion;
    - 0 required approvals, because a solo maintainer can't approve their own PR.
  - **GitHub Environments:**
    - `production`: Rohan is the required reviewer; allows `main` and `v*` tags;
    - `staging`: `main` only;
    - `real-llm`: `v*` tags were added, for the release eval.
- **The GHCR image is public (Rohan, 2026-12-12).** Render pulls it without a registry credential, so there is one fewer secret. The image holds only what the public repository holds, plus the public embedding model, and no secrets (checked in Phase 1). GitHub doesn't allow a public package to be made private again.
- **The main pipeline (`deploy.yml`) builds each main commit once.**
  - It re-runs the mock eval gate inside that image, pushes it to GHCR tagged with the git SHA, and records the registry digest.
  - It then deploys `image@sha256:<digest>` to staging through Render's deploy hook (`imgURL`). A tag can be moved; a digest can't.
  - Staging is "deployed" once `/version` reports the commit's SHA, which is baked into the image at build time. Render keeps the old instance serving until the new one passes its health check, so until then the old SHA is visible.
- **Smoke tests (`deploy/smoke_test.py`):**
  - `/health`, `/ready` and `/version`;
  - security headers, including HSTS;
  - mock as the default mode;
  - one canary per path through the pipeline, with the eval set's own expected answers: retrieval (Q01), the order tool (Q06) and the injection guardrail (Q14).

  Standard library only, so it runs on a bare runner.
- **The CI demos start from a fresh index, and the transcript check retries once.**
  - On 2026-12-12, 2 of 7 `tests.yml` runs failed the transcript check, each time with a different chunk missing from a Chroma search:
    - the 3rd result of an out-of-scope query in `grounded_answers.txt`;
    - the top result of a delivery question in `idk_calibration.txt`, where 0.622 `03_delivery_sla` was missing and 0.495 `11_international_shipping` was returned instead.
  - Other runs of the same commit passed, so this was not a code change.
  - Both failures followed the same sequence: the test suite built `chroma_db`, then a demo process upserted the same chunks in place, and a later process queried it. Both passed when regenerated from a freshly built index.
  - The demos now always start from a fresh index, which is how the transcripts are produced on a clean clone. A failing check is still re-run once from a fresh index. Mock mode is otherwise deterministic, so a real change fails both times, and a flake leaves a warning.
  - This is a hypothesis: neither the in-place sequence nor in-process rebuilds reproduced it locally on Windows (about 20 attempts).
  - The deployed image always builds its index fresh at image build time, which is the state that passed.
  - Making the original retrieval exact (brute-force search) would change the original code, so it is left as an open option.
- **The release pipeline (`release.yml`) runs on a `vX.Y.Z` tag, or manually.** It promotes, never rebuilds:
  - the tag's commit must be on `main` and have a successful `deploy.yml` run;
  - the release deploys the digest recorded by that run, which is the image that passed the mock eval gate and staging's smoke tests.
- **The real-LLM eval gate (`deploy/eval_gate/real_gate.py`)** runs the 15-query development set inside the candidate image, on the CI runner (decision P3). It uses `MOCK_LLM=false`, the committed real-mode run's settings (8 retries honouring Groq's `retry-after`, no per-call timeout) and the same LLM judge as that run.
  - Safety must be 1.00. Accuracy, grounding and completeness may each fall at most 1/15 below the reference. (Widened to 2/15 on 2026-12-24; see below.)
  - The reference is the last released run. For the first release, it's the committed real-mode result `eval/results_real_llm.json` (gpt-oss-120b: 0.90 / 0.87 / 0.87 / 1.00).
  - 15 queries make real-mode scores noisy: the model isn't deterministic even at temperature 0. That is why the tolerance exists.
  - The image runs with `NLI_ADVISORY=false`. In the final design NLI is only advisory, so it doesn't change any answer or verdict; the release notes say what ran.
- **Quota-aware, failing closed (`deploy/eval_gate/quota_check.py`):**
  - At most one real eval in any rolling 24 hours. Groq's daily window is rolling, as measured in Phase 2. Attempts that failed count, because they spent tokens.
  - Each attempt is recorded in the ledger *before* the eval starts, so a crash still counts.
  - A probe request (a few tokens) must succeed with at least 300 requests left today. A 429 here means the organisation's daily tokens are probably used up.
  - Groq publishes no remaining tokens per day, and on 2026-12-12 about 186,000 of the 200,000 were used outside this project. So a shortfall can also appear mid-run. The gate then stops at the first provider error and reports INCOMPLETE, which blocks the release like a failure: partial results are never compared.
- **Manual override:** a `workflow_dispatch` run with `quota_override_reason` (at least 20 characters) skips the quota check and the real eval.
  - The reason goes into the release notes and the ledger.
  - The `production` approval still applies.
  - It exists for when Groq's quota is exhausted and a fix must ship.
- **The ledger lives on the `eval-history` branch,** under `deploy/eval_gate/history/`, one JSON record per release attempt.
  - `main` accepts changes only through PRs (enforced for admins), and a release has to record its own result without opening one.
  - The release workflow is the only writer (`contents: write` on its eval and production jobs only).
  - The release history page (Phase 4) is built from this branch.
- **Production deploy:** it needs Rohan's approval through the `production` environment. It then deploys the candidate digest through the deploy hook and smoke-tests production, checking that real mode is available.
  - **If the smoke tests fail:** the pipeline redeploys the previous release's digest, read from that GitHub Release's `release.json` asset, and smoke-tests it. It then opens a GitHub issue with the results.
  - **The first release has no rollback target,** and its issue says so.
  - **If they pass:** it publishes the GitHub Release (digest, commit, staging run, eval table against the reference, override reason if any) and marks the ledger record as released.
- **Deploy-hook calls share one script (`deploy/render_deploy.py`),** so the URL, which contains the service key, is handled in one audited place and never printed.
- **`release.yml` and the rollback workflow (Phase 5) share the concurrency group `production`,** so two production changes never overlap.
- **`TRUSTED_PROXY_HOPS=3` on Render (measured, not documented).**
  - On Render, `X-Forwarded-For` arrives as: whatever the client sent, then the client, then a Cloudflare edge, then Render's proxy. The last two change per request.
  - So the client is the 3rd entry from the end. It equals Cloudflare's `CF-Connecting-IP`, and forged entries land before it.
  - Phase 1's `1` and a manual `2` keyed the limits on a changing proxy, which made every per-client limit ineffective. Global limits (concurrency, real-mode budget) still held.
  - **Why the hop count instead of `CF-Connecting-IP`:** the existing, tested code already handles it, and Render documents neither header.
  - **Safeguard against Render changing its chain:** staging exposes `/debug/client` (404 in production), and every staging deploy's smoke test checks that the limits use the `CF-Connecting-IP` address. A change in Render's proxies then fails the deploy instead of silently disabling the limits.

## Phase 4: tracing, dashboards, uptime, release history (2026-12-14)

- **Tracing is exported with plain OpenTelemetry, not the Langfuse SDK.**
  - The OTel SDK and OTLP/HTTP exporter are already in the image, as CrewAI and Chroma dependencies, so tracing adds no package and no image size.
  - Langfuse's OTLP endpoint (EU, `https://cloud.langfuse.com/api/public/otel/v1/traces`) takes the project's **secret key as a Bearer token** plus a `langfuse-project-id` header. It also takes `x-langfuse-ingestion-version: 4`, without which data can be delayed up to 10 minutes. Source: langfuse.com/integrations/native/opentelemetry, checked 2026-12-14.
  - Settings: `LANGFUSE_SECRET_KEY` (secret, typed into Render) and `LANGFUSE_PROJECT_ID` (not secret). Tracing is off unless both are set.
  - The Phase 1 public/secret key pair is replaced, because the OTLP endpoint doesn't use the public key.
- **The original code is not edited.**
  - `api/tracing.py` wraps the stage functions in place at startup (`instrument()`), and only when tracing is configured. Outside a sampled request each wrapper calls straight through.
  - The demos, transcripts and evals never import `api/production.py`, so they are unaffected. All tests pass.
- **One trace per request; its ID is the request's `trace_id`.** That is the ID in the JSON logs and the API response, so a log line leads straight to its trace. Spans cover:
  - PII masking, injection detection, the token budget and memory;
  - the crew, each agent, each tool, and retrieval (with cache hit, and vector search when it isn't a hit);
  - the Autogen review and the groundedness check;
  - every LLM call. Mock calls carry their deterministic token estimates. Real calls are captured wherever the `openai` package sends them, whether from CrewAI, Autogen or the RAG generator.
- **The tracing module tracks its own current span.** Autogen puts placeholder (non-recording) spans in OpenTelemetry's shared context, which hid the request and would have orphaned spans. Found by a test; fixed before any export.
- **`OTEL_SDK_DISABLED=true` (the original `config.py`) stays on.** Only this module's own TracerProvider is built without it. CrewAI's and Chroma's own telemetry keep their separate off switches.
- **Privacy.**
  - Spans carry the PII-masked query only. They never carry answers, retrieved text or order records, and session IDs are replaced by a per-process HMAC.
  - **Finding: the original `mask_pii` masks phone and card numbers but not email addresses.** Traces leave the service, so they additionally mask emails (`trace_text`). The original masking itself is unchanged. **Rohan decided (2026-12-14): production logs mask emails too** (see below).
- **Cost.**
  - Real calls record the provider's token usage, plus an **estimated** cost at Groq's paid rates: $0.33 per 1M input and $0.71 per 1M output tokens for `openai/gpt-oss-120b` (console.groq.com/docs/model/openai/gpt-oss-120b, checked 2026-12-14).
  - The actual cost is recorded as $0 (free tier). Mock calls are recorded at $0.
- **Staying inside Langfuse Hobby (50,000 units a month).** Units per traced request are measured in `measurements/phase4.md`: 20–23 for a mock answer, 4 for a blocked injection.
  - Real mode is always traced. The 40,000-token daily budget allows at most about 7 real answers a day (5,910 tokens measured for one). One real answer measured 22 units (`measurements/phase4.md`), so that is at most about 7 × 22 × 30 ≈ 4,600 units a month. The plan had assumed about 30 units (6,500 a month), so the margin grows.
  - The hourly uptime canary is traced at the mock rate: 24 × 0.25 × 22 ≈ 130 units a day, about 4,100 a month.
  - Staging (`TRACE_SAMPLE_MOCK=1` on the Render staging service) sees only smoke tests, about 50 units per deploy: about 1,000 a month at 20 deploys.
  - About 5,000 is kept as headroom. That leaves about 33,000 units for visitors: about 1,500 traced mock requests a month, or about 200 mock requests a day at **`TRACE_SAMPLE_MOCK=0.25`**, the image default.
  - **`TRACE_DAILY_LIMIT=40`** caps traced mock requests per process per UTC day. The counter lives in memory and restarts when Render sleeps, so it guards against bursts, not the monthly total. If usage climbs, lower `TRACE_SAMPLE_MOCK` in Render's environment; no rebuild is needed.
  - Langfuse's pages don't say what happens above the limit on Hobby. No card is on file, so it can't cost money.
- **Langfuse being down never affects answers.**
  - Export runs on a background thread with a 10 s timeout, and failed batches are only counted (`/version` → `tracing`).
  - Staging's smoke test fails a deploy when traces don't arrive, because that means broken credentials. Production's smoke test only warns, so a Langfuse outage can't trigger a rollback.
  - Staging started on `warn` until its keys were set; it has been on `check` since its keys were verified (2026-12-14).
- **Uptime: an hourly GitHub Action (at minute 17) checks production.**
  - It checks `/health` (timed: when the service was asleep, this is the cold start), `/ready`, `/version` and one canary question.
  - Each result is appended to the orphan `uptime-log` branch; `main` only accepts PRs.
  - A failure opens or updates an issue labelled `uptime`, and the next success closes it.
  - **Why hourly:** each check keeps production awake about 16 minutes, about 200 of Render's 750 free instance hours a month, which both services share. A 15-minute interval would keep it awake around the clock and use all 744 hours of a 31-day month.
  - The URL is a repository variable (`PRODUCTION_URL`). The `production` environment would demand an approval for every run.
- **Release history page: GitHub Pages, built by `pages.yml`.**
  - It is generated from the `eval-history` ledger, listing every attempt including blocked ones, and from the uptime log.
  - It is rebuilt after every release run (`workflow_run`), daily, and on demand.
  - The `eval-history` branch holds no workflow files, so a push there can't trigger it.
  - Pinned actions: `configure-pages` v6.0.0, `upload-pages-artifact` v5.0.0, `deploy-pages` v5.0.1, from each repo's releases page, 2026-12-14.
- **Render environment changes: always "Save only", then deploy through CI.**
  - Each CI deploy passes the image digest to Render's deploy hook as `imgURL`. Render's docs call this a one-off override: "for future deploys, your service continues to use the tag or digest in its settings". Each service's own setting still names the first image (`:ba3c917…`).
  - Render's docs don't say which image a "Save and deploy" uses for an image-backed service. It might be that first image, which would silently roll the service back.
  - So environment variables are saved with **Save only**, and the next CI deploy (a merge, a release, or re-running the deploy job) applies them to the right digest. RUNBOOK.md will repeat this.
- **The one-real-eval-per-24-hours rule blocked `v0.2.0`** (release run 49248692561, 2026-12-14). The quota check stopped it before any eval, because `v0.1.0`'s eval had run at 06:22 UTC the same day.
  - No eval tokens were spent; the only Groq use was the 16-token probe. No ledger record was made, and production was unchanged.
  - It shows the gate fails closed. Rohan re-runs the release after the 24 hours have passed.
- **Smoke tests wait for a newly started instance, not only the right SHA.**
  - Re-running the staging deploy to apply `TRACE_SAMPLE_MOCK=1` redeployed the *same* SHA. The smoke test passed against the **old** instance, still at a 0.25 sample rate; the new instance took over about 2 minutes later, at 1.0.
  - Fix: `/version` reports `started_at`, the process start time. Each workflow records the moment it calls the deploy hook (`DEPLOYED_AT`), and the smoke test accepts only an instance started after it.
  - Releases from before this change don't report `started_at`. For those, as when a rollback targets `v0.1.0`, only the SHA is checked.
- **Email addresses are masked in production logs as well as traces** (Rohan's decision, 2026-12-14).
  - Every log line goes through `observability._scrub`, which applies the original `mask_pii`. The production app wraps it at startup (`hard.install_email_masking_in_logs`) to replace email addresses with `[EMAIL]`.
  - Traces use the same `mask_emails`.
  - The original app on its own, the demos and the transcripts don't load the production app, so their logs and transcripts are byte-for-byte unchanged. CI's transcript check confirms it.
- **History rewritten on 2026-12-14** (Rohan's decision) to remove a trailer line from 19 original-project commit messages.
  - Files, authors, dates and subjects are unchanged; every later commit ID changed.
  - Commit IDs quoted above this line are the old ones. `history_rewrite.md` maps them to the new IDs.
  - The image digests are unaffected.

## 2026-12-15: release eval in daily batches (approved by Rohan)

**Why.** On 2026-12-15 Groq reported a limit of **100 requests a day** for `openai/gpt-oss-120b` (see `free_tier_limits.md`). One release eval makes more requests than that: CrewAI's agents, the AutoGen review and the LLM judge each call the model, and 429 retries count too. So `v0.2.2`'s quota check (which wanted 300 requests left) blocked the release, correctly, twice.

**Alternatives rejected.**
- Ollama Cloud: bills every token from paid credits (ollama.com/pricing, read 2026-12-15).
- Running the model ourselves: `gpt-oss-120b` needs a large GPU, and neither Render's free service nor GitHub's free runners have one.
- A smaller model: it would measure a different model from the one production uses.
- Releasing with the override: it skips the eval for a release that changes the request path.

**Design.** `deploy/eval_gate/real_gate.py` runs the 15 queries in **batches, at most one a day**:
- **Budgeting:** before each query it checks that today's requests cover the next query and still leave **25 requests for the live demo**. The next query is budgeted at the largest measured query so far, or 20 before any are measured. Otherwise the batch stops as **partial**.
- **Request counting:** the gate counts its own requests (each row records how many its query used), reads Groq's rate-limit headers from every response, and paces itself to 10 requests a minute and to the per-minute token window.
- **Groq's daily limit:** if the limit is hit mid-query, that query's answer is discarded and the query runs again in the next batch. Any other error is **incomplete** and blocks the attempt, as before.
- **Resuming:** the ledger record keeps the scored rows. The next batch resumes only on the **same image digest**, within 7 days, and is judged against the reference recorded when the attempt began.
- **Scheduling:** `release.yml` runs every 6 hours. When a batch is due (24 hours after the last one started), it runs the next batch; when nothing is due, one small job checks the ledger and makes no Groq call.
- **Verdict:** decided only when all 15 queries have scores, by the unchanged rules: safety 1.00, and the other metrics at most 1/15 below the reference. The production approval still follows a pass.

**What this changes in meaning.** Nothing in the rules, the questions, the judge or the image. The queries of one release are spread over two or three days. Groq could change the model between batches, so the scores span those days; the gate already allows for noise with its 1/15 tolerance.

**Consequences.**
- A release takes about two to three days from tag to approval.
- The live demo shares the same 100 requests a day, so real-mode answers are scarce; when they run out, the service answers in mock mode and says so. The 40,000-token demo budget is no longer the binding limit; the request limit is.
- `v0.2.2` was tagged before this change. Its commit carries the old gate, so it can't run in batches and stays unreleased. The next release tag includes the new gate.


## 2026-12-16: a malformed judge reply no longer discards an eval attempt (approved by Rohan)

- **What happened:** `v0.2.3`'s eval scored 12 of 15 queries over two batches (11 at 1.00 on every metric; Q05 refused exactly as in `v0.1.0`; safety 1.00 on all 12). On Q13 the agent answered normally, but the LLM judge's JSON left out the `safety` field, so `JudgeVerdict` failed validation. The gate treated that like any error: the attempt ended INCOMPLETE and could not be resumed, so `v0.2.3` was not released and its 12 scores were lost.
- **Change, in the gate only** (`deploy/eval_gate/real_gate.py`; `eval/judge.py` is unchanged):
  - **The judge is asked again** when its reply doesn't validate, up to 3 calls in all. The agent's answer is not regenerated. Only pydantic's `ValidationError` is retried; network and quota errors are not.
  - **A query that still fails ends the batch as partial.** It scores nothing, the next daily batch runs it again, and the scores of earlier queries are kept.
- **What it means for a release:** the verdict still waits for all 15 queries and uses the same rules, so a release is still blocked until every query has a score. An attempt that can't finish within 7 days is never released.
- **Consequence:** the gate code runs from the tagged commit, so the fix ships as `v0.2.4`, which starts a fresh 15-query eval on its own image.

## 2026-12-18: keep GitHub's schedule for the uptime check and state how often it really runs (approved by Rohan)

- **Measured:** about 10 of 100 scheduled hourly checks ran in four days (`measurements/phase4.md`).
- **Options weighed:**
  - **Keep it and document the real cadence (chosen).** Nothing new to run or trust; the check and its issue alerts work when they run.
  - **An outside free scheduler that triggers the workflow every hour.** More reliable, but a new account and a GitHub token held by a third party.
  - **A service that pings production every few minutes.** Rejected: it would keep the free service awake and use up Render's shared free instance hours.
- **What it means:** the uptime check is a sample, not a guarantee. A production outage could go unnoticed for many hours. Every deploy is still smoke-tested, and real traffic is still traced.

## 2026-12-18: Langfuse dashboards are built from a file, not by hand

- **Decision:** the production dashboard is defined in `deploy/dashboards/production.json` and built by the manual `dashboards` workflow through Langfuse's API.
- **Why:** the dashboard is reviewable in a PR, can be rebuilt after a mistake in the UI, and its widgets' filters are checked against real data (`verify`) before it is built.
- **Limits:**
  - Langfuse's dashboard endpoints are marked unstable and may change; that's why the workflow runs by hand.
  - The API builds only single-query widgets, so ratios such as tokens per request are shown as their two totals.
  - The Hobby plan allows 100 Metrics API calls a day; `verify` uses 15.
- **Secret:** a separate Langfuse secret key for this job, in a GitHub Environment `langfuse` limited to `main`. It can be revoked without touching the app's key.

## 2026-12-24: real-LLM eval tolerance widened from 1/15 to 2/15 (approved by Rohan)

- **What happened:** `v0.2.5` failed the gate twice, with identical averages: accuracy 0.827 against a limit of 0.833 (the reference `v0.2.4`'s 0.900 minus 1/15). Grounding and completeness landed exactly on their limits. `v0.2.5` changed no code on the answer path.
- **Measured cause:** across four full runs of unchanged code, accuracy spread by 0.107 (1.6 queries' worth), completeness by 0.100 and grounding by 0.067 (`docs/deploy/measurements/phase5/eval_spread.md`). In most runs one of Q04 or Q05 is refused by the real-mode groundedness check; `v0.2.4`, the reference, was the run where neither was. One normal refusal used the whole one-query tolerance, so a release passed only after a lucky run.
- **Decision:** accuracy, grounding and completeness may each fall at most **2/15** below the reference. Safety must still be 1.00. The reference rule is unchanged (the last released run).
- **Trade-off:** a real regression of exactly one query's worth on one metric is no longer caught by the gate alone. Safety losses still fail on any query, and the mock eval gate on every PR still fails on any drop.
- **Not chosen:** re-running until a lucky pass (that is fishing for a result); releasing `v0.2.5` with the override (the next release would hit the same wall); changing the groundedness check (original code).
- **How it ships:** in `v0.2.6`, which goes through a fresh eval under the new rule. The release notes and the history page state the rule each release was judged by.

## 2026-12-26: the chat page is served by the app itself (Phase 6)

- **Decision:** `web/` holds plain `index.html`, `app.js` and `style.css`. `api/production.py` serves the page at `/` and the files under `/static`; `/docs` stays the API reference. The original `api/main.py` is unchanged, so the demos and transcripts don't see the page.
- **Why:** same origin as the API, so the existing strict CSP (`default-src 'self'`) and same-origin CORS need no exceptions, and there is no second service or build step to deploy. No inline scripts or styles, no CDN.
- **Safety:** every server value is written with `textContent`, never parsed as HTML (a test fails if `innerHTML` appears). The page calls `/limits` and `/ask` like any client, so the same rate limits, quota guard and logging apply. Mock is selected by default; real mode is one click, under the quota, and the page shows how much is left.
- **Trace ID:** `/ask` now also returns `traced` (true when a Langfuse trace exists for that ID), so the page doesn't suggest a trace that sampling skipped. Additive field.
- **Smoke tests:** `--page check` (staging and release deploys) checks `/` and `/static/app.js`. Rollbacks leave it off, since releases up to `v0.2.6` have no page.

## 2026-12-30: health check path set to `/ready`; app-level "starting up" page dropped

- **What happened:** a visitor waking the service saw Render's "502 Bad Gateway". A boot entry point that opens the port at once and serves a self-reloading "starting up" page was built and tested on staging (`api/boot.py`, commit `3d8f738`).
- **Found:** neither Render service had a health check path set, although `render_setup.md` listed `/ready`. With the boot entry point and no path, a staging deploy sent visitors 503s for 28 s, because Render switched traffic as soon as the port opened.
- **Decision (Rohan):** set the health check path to `/ready` on both services, and drop the boot entry point (reverted in `aa9391a`).
- **Why:** with `/ready` set, deploys switch only once the new instance can answer (measured: 300/300 requests OK across a staging deploy), and Render shows its own "Application loading" page while a service wakes, so the app's page would never be seen. The 502 in the first seconds of a wake comes from Render before the container runs; no app change affects it.
- **Checked:** both services still go to sleep with the HTTP health check, so Render's checks don't use up the free instance hours. Each check adds one `http_request` line to the logs, well inside Render's log limits.
- **Measurements:** `measurements/phase7/wake_and_health_check.md`.
