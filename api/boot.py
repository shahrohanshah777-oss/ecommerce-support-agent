"""Deployed entry point: opens the port at once, then loads the app.

Run:  uvicorn api.boot:app        (deploy/Dockerfile's CMD)

Why it exists: importing the full app (CrewAI, ChromaDB, onnxruntime, ...) takes
about a minute on the free instance, and uvicorn opens its port only once the app
is imported. A visitor whose click wakes the sleeping service got the host's own
"502 Bad Gateway" page for all of that time. This module is small, so the port opens
in a second or two; it answers "starting up" until the real app is ready:

  * the configuration is still checked first, synchronously: invalid environment
    stops the process before the port opens, exactly as before (api/settings.py);
  * at lifespan startup a background thread imports api.production. If that import
    fails, the process exits with status 1, so the host sees a failed start;
  * until it is done, every request gets 503 with Retry-After: a browser asking for
    a page gets a short "Starting up" page that reloads itself every few seconds
    (a meta refresh: no script, which the CSP would block); anything else gets JSON;
    a WebSocket is closed;
  * /health and /ready are 503 too, so the host's health check (/ready) still only
    sends traffic to a new deploy once it can answer: deploys stay zero-downtime;
  * once loaded, every request goes straight to api.production's app, unchanged.

api.production has no startup or shutdown handlers (tests/test_boot.py checks), so
this module answers the lifespan events itself.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import threading
import time
import traceback

from api.settings import load_settings

SETTINGS = load_settings()  # fail fast, before the port opens (as api.production did)

from api import hardening as hard  # noqa: E402  (small: standard library and config only)

RETRY_AFTER_S = 5
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")

_state: dict = {"app": None, "thread": None, "started": None}
_lock = threading.Lock()


def _import_app():
    """The real app. Replaced in tests."""
    return importlib.import_module("api.production").app


def _load() -> None:
    t0 = time.perf_counter()
    try:
        real = _import_app()
    except BaseException:  # includes SystemExit: the import must succeed or the process stops
        traceback.print_exc()
        print("api.boot: the app failed to import; exiting with status 1", file=sys.stderr, flush=True)
        os._exit(1)
    _state["app"] = real
    print(json.dumps({"event": "boot_ready", "import_s": round(time.perf_counter() - t0, 2)}), flush=True)


def start() -> None:
    """Start importing the real app in the background (once)."""
    with _lock:
        if _state["thread"] is None:
            _state["started"] = time.time()
            _state["thread"] = threading.Thread(target=_load, name="boot-import", daemon=True)
            _state["thread"].start()


STARTING_PAGE = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="{RETRY_AFTER_S}">
  <title>Starting up: Nykaa support agent</title>
  <link rel="stylesheet" href="/static/style.css">
</head>
<body>
  <header>
    <h1>Nykaa support agent</h1>
  </header>
  <main>
    <section class="notice" aria-live="polite">
      <p><strong>Starting up.</strong> The service sleeps when nobody has used it for a while,
        and your visit woke it. Loading usually takes about a minute.</p>
      <p>This page reloads itself every {RETRY_AFTER_S} seconds and shows the demo once it is ready.</p>
    </section>
  </main>
</body>
</html>
""".encode()


def _style() -> bytes:
    with open(os.path.join(WEB_DIR, "style.css"), "rb") as f:
        return f.read()


async def _respond(send, status: int, ctype: str, body: bytes, extra=()) -> None:
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", ctype.encode()), (b"content-length", str(len(body)).encode()),
        (b"cache-control", b"no-store"), *extra]})
    await send({"type": "http.response.body", "body": body})


async def _starting(scope, receive, send) -> None:
    """What every HTTP request gets until the real app is loaded."""
    path, method = scope["path"], scope["method"]
    if path == "/static/style.css" and method in ("GET", "HEAD"):
        await _respond(send, 200, "text/css; charset=utf-8", _style())
        return
    retry = [(b"retry-after", str(RETRY_AFTER_S).encode())]
    accept = dict(scope.get("headers") or []).get(b"accept", b"").decode("latin-1")
    if method in ("GET", "HEAD") and "text/html" in accept:
        await _respond(send, 503, "text/html; charset=utf-8", STARTING_PAGE, retry)
        return
    body = json.dumps({"detail": "Starting up: the service was asleep and is loading. "
                                 f"Try again in {RETRY_AFTER_S} seconds.",
                       "starting": True, "retry_after_s": RETRY_AFTER_S}).encode()
    await _respond(send, 503, "application/json", body, retry)


# The same security headers as the real app, on the "starting up" responses only
# (the real app adds its own, so its responses are not wrapped twice).
_starting_app = hard.SecurityHeaders(_starting, hsts=SETTINGS.is_deployed)


async def _lifespan(receive, send) -> None:
    while True:
        message = await receive()
        if message["type"] == "lifespan.startup":
            start()
            await send({"type": "lifespan.startup.complete"})
        elif message["type"] == "lifespan.shutdown":
            await send({"type": "lifespan.shutdown.complete"})
            return


async def app(scope, receive, send) -> None:
    if scope["type"] == "lifespan":
        await _lifespan(receive, send)
        return
    real = _state["app"]
    if real is not None:
        await real(scope, receive, send)
        return
    if scope["type"] == "websocket":
        await receive()  # websocket.connect
        await send({"type": "websocket.close", "code": 1013, "reason": "starting up"})
        return
    await _starting_app(scope, receive, send)
