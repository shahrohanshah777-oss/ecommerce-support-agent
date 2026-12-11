"""Deployed entry point: the unchanged FastAPI app from api/main.py, plus what a
hosted service needs. Run:  uvicorn api.production:app

Adds, without editing api/main.py (so the graded demo and its transcripts are
untouched):
  * fail-fast configuration: invalid environment stops the process at import
    with a message naming each bad variable (api/settings.py);
  * GET /ready   readiness: 200 only once the index is open, the embedding model
                 is loaded (warmed in the background at startup, so the first
                 customer request isn't the slow one) and, in real-LLM mode,
                 the LLM settings are present. 503 with the failing check otherwise;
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
from rag.chunking import STRATEGIES  # noqa: E402
from rag.index import embed, get_collection  # noqa: E402

_warm = {"done": False, "error": None, "seconds": None}


def _warm_up() -> None:
    """Load the embedding model and open the index once, off the request path."""
    t0 = time.perf_counter()
    try:
        embed(["warm-up"])
        for name in STRATEGIES:
            get_collection(name).count()
        _warm["done"] = True
    except Exception as exc:  # reported by /ready; the process keeps serving /health
        _warm["error"] = f"{type(exc).__name__}: {exc}"
    _warm["seconds"] = round(time.perf_counter() - t0, 2)


threading.Thread(target=_warm_up, name="warm-up", daemon=True).start()


def ready() -> JSONResponse:
    checks: dict[str, object] = {}
    try:
        counts = {name: get_collection(name).count() for name in STRATEGIES}
        checks["index"] = "ok" if all(counts.values()) else f"empty collection: {counts}"
    except Exception as exc:
        checks["index"] = f"error: {type(exc).__name__}"
    checks["embedding_model"] = ("ok" if _warm["done"] else
                                 f"error: {_warm['error']}" if _warm["error"] else "loading")
    if not config.MOCK_LLM:  # validated at startup; re-checked here so a /ready caller sees it
        checks["llm_settings"] = "ok" if os.environ.get(config.LLM_API_KEY_ENV, "").strip() else "missing API key"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ready" if ok else "not ready", "checks": checks,
                         "warm_up_seconds": _warm["seconds"]}, status_code=200 if ok else 503)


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
