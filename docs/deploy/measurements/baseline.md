# Phase 0 measurements: does the app fit a free host?

**Run:** GitHub Actions [measure-footprint #48758984659](https://github.com/shahrohanshah777-oss/ecommerce-support-agent/actions/runs/48758984659), commit `15801f8`, 2026-12-11. The runner was `ubuntu-24.04` with 4 vCPU, 15.7 GB RAM, Docker 28.0.4 and cgroup v2. Raw output is in [`phase0/`](phase0/). The tooling is in `deploy/measure/` and `.github/workflows/measure-footprint.yml`.

Two images were built from the same commit and the same application code:

| Image | What it is |
|---|---|
| **baseline** | The app as it is today: `python:3.12-slim`, CPU-only `torch==2.15.0`, then `requirements.txt` unchanged. The embedding model and Chroma index are baked in at build time, so cold start doesn't include a download (`deploy/measure/Dockerfile.baseline`). |
| **onnx** | The same app and requirements **minus `sentence-transformers`**, so torch, transformers, scikit-learn and scipy are not installed. Query and chunk embeddings come from the official ONNX export of `all-MiniLM-L6-v2` at the same pinned revision (`1110a24`), run with `onnxruntime`, which chromadb already installs. For this measurement only, a stand-in `sentence_transformers` package supplies it, so no application file changed (`deploy/measure/Dockerfile.onnx`). |

Each image was measured twice: **unconstrained**, and under **Render's free limits** (`--memory=512m --memory-swap=512m --cpus=0.1`, so no swap and a hard OOM kill above 512 MiB). Each run did the same things in order: started the container and timed it until the first `200` from `GET /health`; sent one mock `POST /ask`; sent 10 more `/ask` requests with distinct eval-set queries; held a 2-turn WebSocket chat.

Memory units are MiB (2^20 bytes). Image sizes are MB (10^6 bytes).

## Results

| | baseline | onnx |
|---|---|---|
| Image size, uncompressed (`docker image inspect`) | 2,514 MB | **1,272 MB** |
| Image size, gzip'd (`docker save \| gzip -1`, ≈ registry download) | 926 MB | **519 MB** |
| `site-packages` | 2.3 GB (torch alone 828 MB) | 1.1 GB |
| Build time on the runner | 76 s | 43 s |
| **Unconstrained** | | |
| Cold start: `docker run` → `/health` 200 | 6.3 s | 3.5 s |
| Process RSS after startup (uvicorn, PID 1) | 670 MiB | 267 MiB |
| Process peak RSS (VmHWM), end of run | 809 MiB | 450 MiB |
| Container cgroup `memory.peak`, end of run | 542 MiB | 362 MiB |
| First mock `/ask` (loads the embedder) | 263 ms | 298 ms |
| Next 10 mock `/ask`: p50 / p95 | 86 / 96 ms | 85 / 94 ms |
| WebSocket chat, 2 turns | 87, 84 ms | 85, 86 ms |
| **Render free limits (512 MiB, 0.1 CPU)** | | |
| Cold start: `docker run` → `/health` 200 | 65.4 s | **33.5 s** |
| First mock `/ask` | 3,194 ms | 7,897 ms |
| Second mock `/ask` | **OOM-killed** (exit 137, cgroup peak 512.0 MiB) | ok |
| Next 10 mock `/ask`: p50 / p95 | — | **3,300 / 3,799 ms** |
| WebSocket chat, 2 turns | — | 3,100, 3,101 ms |
| Container cgroup `memory.peak` | 512.0 MiB (the limit) | **362 MiB** |
| Process peak RSS | 780 MiB | 451 MiB |

**The app as it is today doesn't fit Render's free tier.** It starts, answers one request, and is OOM-killed on the second. The torch-free image completes the whole run with about 150 MiB of headroom by the cgroup measure.

### Where the memory goes (`import_profile.json`)

Resident memory after each step, in the order the app loads things, from one process inside each image (unconstrained):

| Step | baseline RSS (Δ) | onnx RSS (Δ) |
|---|---|---|
| Python interpreter | 16 | 16 |
| `fastapi` + `pydantic` | 45 (+29) | 45 (+28) |
| `chromadb` | 89 (+43) | 90 (+45) |
| `sentence_transformers` → **torch** | **500 (+411)** | 90 (+0, not installed) |
| `crewai` | 593 (+94) | 187 (+96) |
| `autogen_agentchat`, `autogen_ext.openai`, `langchain_core` | 597 (+4) | 193 (+6) |
| `api.main` (whole app imported) | 634 (+37) | 233 (+41) |
| Embedding model loaded + 1 encode | 719 (+84) | 388 (+155) |
| Chroma index opened (both collections) | 751 (+32) | 419 (+31) |
| 1 mock request | 764 (+14) | 427 (+8) |
| 10 more mock requests | 794 (+29) | 435 (+8) |
| **Advisory NLI model** (real mode only) + 1 prediction | **1,687 (+893), peak 1,887** | — (not available) |

- **torch is the single largest cost:** +411 MiB at import, before any model loads.
- The ONNX embedder's session costs more than the torch model itself (+155 vs +84 MiB, mostly onnxruntime's memory arena), but far less than torch plus its model (+495 MiB).
- **The advisory NLI model can't run in 512 MiB in any image.** It alone adds 893 MiB. In real-LLM mode the final design records its scores as advisory and doesn't enforce them (README, "Groundedness when the model paraphrases"), so the deployed image turns it off.
- CrewAI costs about 95 MiB at import. It also installs `lancedb` and `pyarrow` (~400 MB on disk, the two largest packages in the ONNX image), which this app never imports.

### Retrieval is unchanged with the ONNX embedder

`deploy/measure/check_onnx_equivalence.py` embeds every chunk and **65 queries**: every demo, calibration, retrieval-eval and eval-set (v1 and v2) query, with order IDs stripped as the app does. It does this with both embedders and compares the results at three levels:

| Level | Windows (local venv) | Linux (baseline image, CI) |
|---|---|---|
| Max absolute difference per vector component | 2.2 × 10⁻⁷ | 1.7 × 10⁻⁷ |
| Min cosine between the two embeddings of the same text | 0.99999988 | 0.99999988 |
| Top-3 chunk IDs, similarity (4 dp), IDK (0.34) and order-policy (0.49) decisions: 65 queries × 2 collections | identical | identical |
| Mock generator output for every query × document × collection (1,690 pairs) | identical | identical |

This is strong evidence, but the deployment plan asks for more before adoption. Phase 1 builds the embedder behind a config flag, then reruns the retrieval eval, the IDK calibration and both eval sets with it and diffs them against the committed results.

### How to read the memory numbers

- **cgroup `memory.peak`** is what a host's memory limit is enforced against. That's why the baseline was killed at exactly 512.0 MiB.
- **Process RSS** is larger than the cgroup figure here because it also counts shared-library pages that were first read by an earlier `docker run` of the same image, which charged them to that container. On a fresh host those pages (reclaimable page cache) would count against the service. That makes **451 MiB peak RSS the conservative figure** for the ONNX image: still under 512 MiB, but with thin margin. Phase 1 should try to reduce it (onnxruntime arena off, 1 intra-op thread) and re-measure.
- Each scenario ran once. Latencies at 0.1 CPU are dominated by CPU throttling (about 10% of one core), not by the app.

### Not measured yet

- **Real-LLM mode in a container.** It needs a Groq key in CI. The README's earlier figure of ~1.7 GB was with the NLI model loaded, consistent with the 1,687 MiB above. Without NLI, real mode adds only HTTP clients, but this will be **measured in Phase 1** before it's enabled anywhere.
- **Render's own spin-up time.** This includes pulling the ~519 MB image; Render says waking "takes about one minute". It will be measured on the real service once it exists, and the Phase 4 uptime check records it continuously.
- The resolved digest of `python:3.12-slim` (the `RepoDigests` lookup came back empty under BuildKit). Phase 1 pins the base image by digest.
