# Phase 1 measurements: the production image (`deploy/Dockerfile`)

Measured by `.github/workflows/measure-footprint.yml`, the same harness and resource profiles as [Phase 0](baseline.md): unconstrained, and Render's free limits (`--memory=512m --memory-swap=512m --cpus=0.1`). Raw output is in [`phase1/`](phase1/). Units: memory in MiB, image sizes in MB (10^6 bytes).

The production image was measured four times as it evolved. Each run below is one GitHub Actions run, all on `ubuntu-24.04` (4 vCPU), some on Azure and some on AWS hosts (see `runner.txt`):

| Run | Commit | Image change since the previous run |
|---|---|---|
| first-build | `3bacdc4` | first version: the builder **deleted all `__pycache__`**, including the libraries' precompiled bytecode |
| repeat-6191944 | `6191944` | bytecode kept, app precompiled |
| repeat-2b75911 | `2b75911` | measurement script only (records the last `/ready` status) |
| **final** | `21dc48c` | readiness checks the real state, retries a failed warm-up; Chroma client created under a lock |

## The image as it stands (final run)

| | Unconstrained | Render free limits (512 MiB, 0.1 CPU) |
|---|---|---|
| Image size | 1,280 MB uncompressed, **522 MB** gzip'd | (same image) |
| `docker run` → `/health` 200 | 3.7 s | 52.9 s |
| `docker run` → `/ready` 200 (model warmed) | 3.7 s | **53.2 s** |
| Warm-up of the embedding model (from `/ready`) | 0.26 s | 4.1 s |
| First mock `/ask` | 139 ms | 1,496 ms |
| Next 10 mock `/ask`: p50 / p95 | 126 / 134 ms | **1,300 / 3,097 ms** |
| WebSocket chat, 2 turns | 148, 132 ms | 1,169, 1,200 ms |
| Container cgroup `memory.peak` (what the limit enforces) | 378 | **387** |
| Process peak RSS | 448 | 467 |
| OOM-killed | no | no |

Compared with Phase 0 under the same limits: the image as it was at the start was OOM-killed on its second request, and the torch-free prototype answered mock requests at p50 3,300 ms. The production image answers at **p50 953–1,450 ms** (range over the four runs). The likely reason is `ONNX_THREADS=1`: with 0.1 CPU, extra threads only compete for the same quota. This wasn't isolated in a separate experiment.

## Run-to-run variation (please read before quoting a number)

| Run | 0.1 CPU: start → ready | 0.1 CPU: warm p50 / p95 | Peak cgroup (either profile) | Peak RSS (either profile) |
|---|---|---|---|---|
| first-build | 78.6 s | 953 / 1,898 ms | 445 | 527 |
| repeat-6191944 | — (health 47.4 s; see below) | 1,098 / 1,200 ms | 397 | 480 |
| repeat-2b75911 | — (health 78.5 s; see below) | 1,450 / 1,594 ms | 439 | 518 |
| final | 53.2 s | 1,300 / 3,097 ms | 387 | 467 |

- **Start-up at 0.1 CPU varies from 47 to 79 s** between runs, with or without the bytecode fix. A single number would be misleading, so the README will quote the range. Render's own wake-up (about one minute, its docs say, and this includes pulling the image) comes on top. That will be measured on the real service in Phases 3 and 4.
- **Memory:** across all runs, the highest cgroup peak was **445 MiB**, against a 512 MiB limit, so the margin is 67 MiB at worst. Process RSS (which also counts shared-library pages; see [baseline.md](baseline.md)) reached 527 MiB once, in the first build. Each run sends only 11 requests and one WebSocket chat. Sessions and the response cache are in memory, so **memory growth under sustained traffic is not yet measured**. Phase 2's abuse script will run hundreds of requests against the limited container, and Phase 2's session caps exist partly for this reason.

## What the bytecode fix changed

From `import_profile.json` (unconstrained, one process):

| Step | first-build (no bytecode) | after the fix (final) |
|---|---|---|
| `import crewai` | 2.58 s, **+190 MiB** | 1.82 s, **+95 MiB** |
| whole app imported (`api.main`) | RSS 271 MiB (peak 298) | RSS 228 MiB |
| embedding model loaded + 1 encode | +114 MiB | +141 MiB |

The memory saving is consistent across all three runs after the fix (+95 MiB each time). The start-up time is not: 0.1 CPU start-up was 78.6 s before the fix and 47–79 s after.

## onnxruntime with the memory arena off

The embedder's own cost was +155 MiB in Phase 0 (arena on, default threads) and is +114 to +143 MiB in the production image (`ONNX_MEM_ARENA=false`, `ONNX_THREADS=1`). That's a modest saving, smaller than hoped. Equivalence was checked with exactly these settings: vectors within 1.4 × 10⁻⁷, identical retrieval and generation on 65 queries ([`phase1/onnx_equivalence_linux_deployed_settings.json`](phase1/onnx_equivalence_linux_deployed_settings.json), run `21dc48c`), and every demo transcript and eval result regenerated identically on Linux (workflow job `onnx-demo-equivalence`, passing on `21dc48c`).

## A readiness bug the measurements caught

In runs `6191944` (0.1 CPU) and `2b75911` (both profiles), `/ready` never turned 200, although `/ask` worked. That means the startup warm-up thread had failed while requests loaded the model themselves. The original `/ready` reported how the warm-up thread *ended*, so a single failure meant 503 forever. On Render, such a deploy would never have gone live. The error itself wasn't recorded (the warm-up didn't log, and the harness kept only the status code).

Fix (`21dc48c`):
- `/ready` checks whether the model **is** loaded;
- a failed warm-up is logged (event `warm_up`, with the error) and retried;
- the Chroma client is now created under a lock. The harness's `/health` polling and the warm-up thread first opened it concurrently, and an `lru_cache` doesn't prevent two threads from both creating it.

In the final run the warm-up succeeded on its first attempt in both profiles. The concurrent client creation is the **likely** cause, but it isn't proven, because the original error wasn't captured. If it happens again, the `warm_up` log event will show the error.

## Real-LLM mode in the container

Workflow `measure-real-mode.yml`, run 48942629231 on `8b30309`, 2026-12-12. Raw output is in [`phase1/real-mode/`](phase1/real-mode/). Settings: `MOCK_LLM=false`, `APP_ENV=staging`, Groq `openai/gpt-oss-120b`, Render's free limits (512 MiB, 0.1 CPU). Two real `/ask` requests were sent 65 s apart; the WebSocket test was skipped to save quota. The key came from the GitHub Environment `real-llm` and was passed to Docker by name only.

| | Real-LLM mode, Render free limits |
|---|---|
| `docker run` → `/ready` 200 (checks include `llm_settings: ok`) | 46.5 s |
| 1st `/ask` ("How many days do I get to return a home decor item?") | 9,132 ms, answered, grounded |
| 2nd `/ask` (cash-on-delivery refund question) | 5,955 ms, answered, grounded |
| Container cgroup `memory.peak` | **366 MiB** |
| Process peak RSS | 442 MiB |
| OOM-killed | no |

- **Memory:** real mode used no more memory than mock mode. Both stayed under the worst mock run (445 MiB cgroup), because with NLI off, real mode only adds HTTP calls to Groq.
- **Latency:** both requests were faster than the README's 15–60 s. Two requests are too few to call this typical.
- **Tokens were not measured.** The API doesn't report token usage per request, and the run kept only the log tail. CrewAI also warned that it counts input tokens approximately ("one token per four characters"). Phase 4's Langfuse tracing will record tokens per request, so the token figures stay those from the README until then.

## Not measured yet
- **The Dockerfile `HEALTHCHECK`.** The measurement runs don't read Docker's health status; Render uses its own HTTP check (`/ready`).
- **`deploy/local.sh`.** It's untested, because the development laptop has no Docker. Phase 7's fresh-clone check runs it.
