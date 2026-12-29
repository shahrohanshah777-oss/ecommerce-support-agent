# Production image for the Nykaa support agent. Build from the repository root:
#   docker build -f deploy/Dockerfile -t nykaa-agent \
#     --build-arg GIT_SHA=$(git rev-parse HEAD) --build-arg BUILD_TIME=$(date -u +%Y-%m-%dT%H:%M:%SZ) .
#
# One image for every environment: staging and production run the same digest and
# differ only in environment variables set on the host (APP_ENV, secrets).
#
# Fits Render's free tier (512 MB RAM, 0.1 CPU; docs/deploy/measurements/):
#   - no torch: embeddings via onnxruntime (EMBEDDING_BACKEND=onnx), advisory NLI off;
#   - the embedding model and the Chroma index are built here, so startup downloads nothing;
#   - one uvicorn worker (a second worker would double memory).

# python:3.12-slim, pinned by digest (multi-arch index, resolved 2026-12-11) so a
# rebuild can't silently change the OS or Python. Update deliberately.
ARG PYTHON_IMAGE=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# ---------------------------------------------------------------- builder --
FROM ${PYTHON_IMAGE} AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/opt/hf \
    HF_HUB_DISABLE_TELEMETRY=1 \
    EMBEDDING_BACKEND=onnx \
    MOCK_LLM=true

# Dependencies go into a virtualenv that is copied whole into the runtime stage.
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY deploy/requirements-deploy.txt deploy/constraints-deploy.txt /tmp/
RUN pip install -r /tmp/requirements-deploy.txt -c /tmp/constraints-deploy.txt \
 && ! pip show torch sentence-transformers >/dev/null 2>&1

# Only what the service needs: no tests, demos, transcripts or docs.
WORKDIR /app
COPY config.py dataset.py governance.py guardrails.py memory.py observability.py pipeline.py ./
COPY api/ api/
COPY crew/ crew/
COPY eval/ eval/
COPY kb/ kb/
COPY llm/ llm/
COPY rag/ rag/
COPY review/ review/
COPY tools/ tools/
COPY web/ web/

# Bake the pinned ONNX model and build both Chroma collections with it, then
# precompile the app's bytecode. pip already precompiled the libraries; keeping
# that bytecode matters: without it every start recompiles CrewAI & co. from
# source (measured: `import crewai` +190 MiB RSS instead of +95 MiB;
# docs/deploy/measurements/phase1.md).
RUN python -m rag.onnx_embedder --download \
 && python -m rag.index \
 && python -m compileall -q /app

# ---------------------------------------------------------------- runtime --
FROM ${PYTHON_IMAGE} AS runtime

ARG GIT_SHA=unknown
ARG BUILD_TIME=unknown

# Debian security updates published since the base image was built. The pinned base
# fixes Python and the OS release; its OS packages still go stale between upstream
# rebuilds (the CI Trivy scan found 9 fixable HIGH CVEs in glibc, OpenSSL and zstd on
# 2026-12-12, when the newest python:3.12-slim was the pinned one). Each commit's image
# is built once and promoted by digest, so this doesn't make deployments drift.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*

# Non-root user; it owns only what the app writes (Chroma for /add-document, logs).
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/hf /opt/hf
COPY --from=builder --chown=app:app /app /app

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    APP_ENV=production \
    MOCK_LLM=true \
    EMBEDDING_BACKEND=onnx \
    NLI_ADVISORY=false \
    ONNX_THREADS=1 \
    ONNX_MEM_ARENA=false \
    LLM_MAX_RETRIES=2 \
    LLM_TIMEOUT_S=60 \
    TRUSTED_PROXY_HOPS=3 \
    REAL_MODE_AVAILABLE=false \
    TRACE_SAMPLE_MOCK=0.25 \
    TRACE_DAILY_LIMIT=40 \
    NYKAA_REQUEST_LOG=/dev/stdout \
    GIT_SHA=${GIT_SHA} \
    BUILD_TIME=${BUILD_TIME} \
    PORT=8000

WORKDIR /app
USER app
EXPOSE 8000

# Liveness for `docker run` and local use (Render uses its own HTTP health check).
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/health', timeout=4)" || exit 1

# exec: uvicorn becomes PID 1 and receives the host's SIGTERM directly.
#   api.boot:app: opens the port at once and answers "starting up" (503) while it
#     imports api.production in the background, so a visitor who wakes the service
#     sees a self-reloading page, not the host's 502 (api/boot.py).
#   --proxy-headers / --forwarded-allow-ips='*': take the scheme (https) from the host's
#     proxy. Uvicorn would also take the client IP from the FIRST X-Forwarded-For entry,
#     which a client can forge, so the per-client limits don't use it. On Render the
#     header arrives as "<anything the client sent>, <client>, <Cloudflare edge>,
#     <Render proxy>" (measured on staging 2026-12-14; the last two change per request),
#     so the client is the 3rd entry from the end: TRUSTED_PROXY_HOPS=3
#     (api/hardening.py client_ip). A wrong value makes every request look like a new
#     client; staging's smoke test checks it against Cloudflare's CF-Connecting-IP.
#   --ws-max-size 16384: WebSocket messages over 16 KiB are refused by the server
#     itself (default 16 MiB), before the app reads them.
#   --no-access-log: every request is already logged once as masked JSON (observability.py).
#   --timeout-graceful-shutdown 25: finish in-flight requests within the host's stop window.
CMD ["sh", "-c", "exec uvicorn api.boot:app --host 0.0.0.0 --port \"${PORT}\" --workers 1 --proxy-headers --forwarded-allow-ips='*' --no-access-log --timeout-graceful-shutdown 25 --ws-max-size 16384"]
