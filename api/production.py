"""Deployed entry point: the unchanged FastAPI app from api/main.py, plus what a
hosted service needs. Run:  uvicorn api.production:app

Adds, without editing api/main.py (so the graded demo and its transcripts are
untouched):
  * fail-fast configuration: invalid environment stops the process at import
    with a message naming each bad variable (api/settings.py);
  * GET /ready   readiness: 200 only once the index is open, the embedding model
                 is loaded (warmed in the background at startup, so the first
                 customer request isn't the slow one) and, in real-LLM mode,
                 the LLM settings are present. 503 with the failing check otherwise.
                 It checks whether the model IS loaded, not how the warm-up
                 thread ended; a failed warm-up is logged and retried;
  * GET /version git SHA, build time, image digest, environment and mode.
GET /health (liveness) stays exactly as it is.

Logs: the deployed image sets NYKAA_REQUEST_LOG=/dev/stdout, so the existing
PII-masked JSON-Lines events (with trace_id) go to the host's log viewer.
"""
from __future__ import annotations

import os
import platform
import threading
import time

from api.settings import load_settings

SETTINGS = load_settings()  # before anything heavy is imported: fail fast

import config  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from api.main import app  # noqa: E402
from observability import log_event, new_trace_id  # noqa: E402
from rag import index as rag_index  # noqa: E402
from rag.chunking import STRATEGIES  # noqa: E402
from rag.index import embed, get_collection  # noqa: E402

_warm = {"attempts": 0, "error": None, "seconds": None, "thread": None}
_warm_lock = threading.Lock()


def _embedder_loaded() -> bool:
    """The real state, not the warm-up thread's outcome: a request may have loaded it."""
    return rag_index._load_embedder.cache_info().currsize > 0


def _warm_up() -> None:
    """Load the embedding model and open the index once, off the request path.
    The outcome is logged, so a failure is visible in the host's logs."""
    t0 = time.perf_counter()
    try:
        embed(["warm-up"])
        for name in STRATEGIES:
            get_collection(name).count()
        _warm["error"] = None
    except Exception as exc:  # reported by /ready, which retries; /health keeps answering
        _warm["error"] = f"{type(exc).__name__}: {exc}"
    _warm["seconds"] = round(time.perf_counter() - t0, 2)
    log_event("warm_up", new_trace_id(), _warm["seconds"] * 1000, attempt=_warm["attempts"],
              status="error" if _warm["error"] else "ok", error=_warm["error"])


def _start_warm_up() -> None:
    with _warm_lock:
        thread = _warm["thread"]
        if thread is not None and thread.is_alive():
            return
        _warm["attempts"] += 1
        _warm["thread"] = threading.Thread(target=_warm_up, name="warm-up", daemon=True)
        _warm["thread"].start()


_start_warm_up()


def ready() -> JSONResponse:
    checks: dict[str, object] = {}
    try:
        counts = {name: get_collection(name).count() for name in STRATEGIES}
        checks["index"] = "ok" if all(counts.values()) else f"empty collection: {counts}"
    except Exception as exc:
        checks["index"] = f"error: {type(exc).__name__}"
    if _embedder_loaded():
        checks["embedding_model"] = "ok"
    else:
        if _warm["error"]:  # the last attempt failed: try again (at most one attempt at a time)
            _start_warm_up()
        checks["embedding_model"] = f"loading (attempt {_warm['attempts']}" + (
            f", last error: {_warm['error']})" if _warm["error"] else ")")
    if not config.MOCK_LLM:  # validated at startup; re-checked here so a /ready caller sees it
        checks["llm_settings"] = "ok" if os.environ.get(config.LLM_API_KEY_ENV, "").strip() else "missing API key"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ready" if ok else "not ready", "checks": checks,
                         "warm_up": {"attempts": _warm["attempts"], "seconds": _warm["seconds"]}},
                        status_code=200 if ok else 503)


def version() -> dict:
    return {
        "git_sha": SETTINGS.git_sha,
        "build_time": SETTINGS.build_time,
        "image_digest": SETTINGS.image_digest,
        "app_env": SETTINGS.app_env,
        "mode": "mock" if config.MOCK_LLM else "real",
        "llm_model": None if config.MOCK_LLM else config.LLM_MODEL,
        "embedding_backend": config.EMBEDDING_BACKEND,
        "nli_advisory": config.NLI_ADVISORY,
        "python": platform.python_version(),
    }


app.add_api_route("/ready", ready, methods=["GET"], tags=["operations"],
                  summary="Readiness: index open, embedding model loaded, LLM settings present")
app.add_api_route("/version", version, methods=["GET"], tags=["operations"],
                  summary="Build and runtime metadata")
