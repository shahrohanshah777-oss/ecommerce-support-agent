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

- **The deployed entry point wraps the graded app instead of editing it.** `api/production.py` imports the unchanged `api.main.app`, validates the configuration first, and adds `/ready` and `/version`. `uvicorn api.production:app` is the image's command; demos and tests keep using `api.main`.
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
- **Readiness warms the model up.** At startup a background thread loads the embedding model and opens the index; `/ready` returns 503 until that's done. **Render's health check path will be `/ready`**, so a new deploy takes traffic only once it can answer, and a deploy whose model fails to load never goes live. `/health` stays the plain liveness check.
- **Image layout:**
  - builder and runtime stages, base image pinned by digest;
  - dependencies in `/opt/venv` from `deploy/requirements-deploy.txt` (same pins as `requirements.txt` minus `sentence-transformers` and `pytest`; a test guards drift) plus `deploy/constraints-deploy.txt` (the measured Linux freeze);
  - only application directories copied (no tests, demos, transcripts or docs);
  - model and index baked in, non-root user (uid 10001), `HF_HUB_OFFLINE=1`.
- **Uvicorn settings:**
  - 1 worker (memory);
  - `--proxy-headers --forwarded-allow-ips='*'`: the client IP is needed for per-IP rate limits, and the container is reachable only through the host's proxy;
  - `--timeout-graceful-shutdown 25`;
  - port from `$PORT`, which Render sets.
- **Real-mode timeouts in the image:** `LLM_MAX_RETRIES=2`, `LLM_TIMEOUT_S=60` (the laptop default stays 8 retries and SDK timeouts). One request can't hold a worker thread for many minutes; Phase 2's quota guard decides what happens on 429s.
- **onnxruntime in the image: `ONNX_THREADS=1`, `ONNX_MEM_ARENA=false`.** With 0.1 CPU, more threads only contend for the same CPU quota. Turning the memory arena off is meant to cut the embedder's +155 MiB (Phase 0); whether it does is measured in `measurements/phase1.md`. Equivalence is checked with exactly these settings.
