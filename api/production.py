"""The deployed app. The image runs it through api/boot.py (uvicorn api.boot:app),
which opens the port first; locally, uvicorn api.production:app also works.

Builds its own FastAPI app from the pieces of api/main.py (the original app, which
is not modified and keeps serving the demos exactly as before):

  * fail-fast configuration: invalid environment stops the process at import
    with a message naming each bad variable (api/settings.py);
  * GET /health  unchanged (liveness), reused from api/main.py;
  * GET /ready   readiness: 200 only once the index is open, the embedding model
                 is loaded (warmed in the background at startup) and, when real
                 mode can be used, the LLM settings are present. It checks whether
                 the model IS loaded; a failed warm-up is logged and retried;
  * GET /version git SHA, build time, image digest, environment and mode;
  * GET /limits  the public limits and today's real-LLM quota, for the chat page;
  * GET /        the chat page (web/index.html; its JS and CSS under /static);
  * POST /ask, POST /add-document and WS /ws/chat/{id}: hardened versions that call
    the same pipeline as api/main.py (Phase 2, docs/deploy/decisions.md):
      - per-client rate limits, a cap on concurrent answers, body/message sizes;
      - /add-document needs ADMIN_TOKEN in staging and production (else disabled),
        and every use is logged;
      - WebSockets: own-origin only, connection caps, idle and lifetime limits;
      - mode per request ("mock" by default, "real" under the quota guard); every
        answer says which mode answered, and why if it is not the one asked for;
      - session memory bounded (number of sessions, messages per session);
  * security headers and same-origin CORS on every response.

Logs: the deployed image sets NYKAA_REQUEST_LOG=/dev/stdout, so the existing
PII-masked JSON-Lines events (with trace_id) go to the host's log viewer. Client
IPs are never logged; a per-process pseudonym (`client`) links one client's events.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import math
import os
import platform
import re
import threading
import time
from dataclasses import dataclass
from typing import Literal

from api.settings import load_settings

SETTINGS = load_settings()  # before anything heavy is imported: fail fast
STARTED_AT = time.time()  # /version: lets a smoke test tell a new instance from the old one

from api import hardening as hard  # noqa: E402

hard.install_per_request_mode()  # before the pipeline modules run any request
hard.install_mode_keyed_cache()
hard.install_email_masking_in_logs()  # Rohan's decision, 2026-12-14 (docs/deploy/decisions.md)

import config  # noqa: E402
import memory  # noqa: E402
from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.concurrency import run_in_threadpool  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from fastapi.routing import APIRoute, APIWebSocketRoute  # noqa: E402
from pydantic import Field, ValidationError  # noqa: E402

from api import main as core  # noqa: E402
from observability import Timer, log_event, new_trace_id  # noqa: E402
from pipeline import PipelineResult, handle  # noqa: E402
from guardrails import mask_pii  # noqa: E402
from api import tracing  # noqa: E402

# Phase 4: Langfuse tracing, on only when its key and project ID are set (api/tracing.py).
tracing.configure(
    secret_key=SETTINGS.langfuse_secret_key.get_secret_value() if SETTINGS.langfuse_secret_key else None,
    project_id=SETTINGS.langfuse_project_id, endpoint=SETTINGS.langfuse_otel_endpoint,
    environment=SETTINGS.app_env, release=SETTINGS.git_sha[:12], sample_mock=SETTINGS.trace_sample_mock,
    daily_limit=SETTINGS.trace_daily_limit)
from rag import index as rag_index  # noqa: E402
from rag.chunking import STRATEGIES  # noqa: E402
from rag.index import embed, get_collection  # noqa: E402

# --- the app ------------------------------------------------------------------------
app = FastAPI(title=core.app.title, version=core.app.version,
              description="Nykaa support agent (CrewAI + Autogen) - deployed service. "
                          "Answers in mock mode by default; real-LLM mode per request, within a daily quota.")

HARDENED = {"/ask", "/add-document", "/ws/chat/{session_id}"}
for _route in core.app.router.routes:  # /health and anything else added to api/main.py later
    if isinstance(_route, (APIRoute, APIWebSocketRoute)) and _route.path not in HARDENED:
        app.router.routes.append(_route)

# Middleware, outermost first: security headers -> CORS -> JSON request log
# (api/main.py's own) -> body size limit -> routes. Starlette's add_middleware puts
# each new one outside the previous, so they are added innermost first.
app.add_middleware(hard.BodySizeLimit, max_bytes=SETTINGS.max_body_bytes)
app.middleware("http")(core.structured_logging)
app.add_middleware(CORSMiddleware, allow_origins=SETTINGS.origins, allow_methods=["GET", "POST"],
                   allow_headers=["content-type"], max_age=600)
app.add_middleware(hard.SecurityHeaders, hsts=SETTINGS.is_deployed)

# --- limits and the quota guard -------------------------------------------------------
Mode = Literal["mock", "real"]
DEFAULT_MODE: Mode = "mock" if SETTINGS.is_mock else "real"
NO_LLM_STATUSES = {"blocked_injection", "rejected_budget"}  # stopped before any LLM call

ASK_LIMIT = hard.RateLimiter(SETTINGS.rate_limit_ask_per_minute, 60)
WS_LIMIT = hard.RateLimiter(SETTINGS.rate_limit_ws_messages_per_minute, 60)
ADMIN_FAILURES = hard.RateLimiter(5, 300)  # 5 wrong admin tokens per client per 5 minutes
BUSY = threading.BoundedSemaphore(SETTINGS.max_concurrent_asks)  # answers in progress (HTTP + WS)
REAL = hard.RealModeGuard(
    available=SETTINGS.real_per_request or not SETTINGS.is_mock,
    daily_budget=SETTINGS.real_llm_daily_token_budget,
    per_ip_per_day=SETTINGS.real_llm_requests_per_ip_per_day,
    reserve=config.TOKEN_BUDGET,  # start a real answer only if a worst-case one still fits
)


def client(scope: dict) -> tuple[str, str]:
    ip = hard.client_ip(scope, SETTINGS.trusted_proxy_hops)
    return ip, hard.client_tag(ip)


# --- one answer, in the mode asked for or mock as the fallback ------------------------
@dataclass
class Answer:
    result: PipelineResult
    mode: Mode
    requested: Mode
    note: str | None
    real_tokens: int
    traced: bool = False  # whether this answer has a Langfuse trace (same ID as trace_id)

    def log_fields(self) -> dict:
        return {"mode": self.mode, "mode_requested": self.requested, "mode_note": self.note,
                "real_tokens": self.real_tokens, "traced": self.traced}


def answer(query: str, session_id: str, requested: Mode | None, ip: str, trace_id: str,
           name: str = "POST /ask") -> Answer:
    """One answer inside one Langfuse trace (when tracing is on and this request is sampled)."""
    requested = requested or DEFAULT_MODE
    with tracing.request_trace(trace_id, name=name, query_masked=mask_pii(query).text, session_id=session_id,
                               mode_requested=requested, model=config.LLM_MODEL) as trace:
        started = time.monotonic()
        a = _answer(query, session_id, requested, ip, trace_id)
        trace.finish(result=a.result, mode=a.mode, mode_requested=a.requested, note=a.note,
                     latency_ms=(time.monotonic() - started) * 1000)
    a.traced = trace.traced
    return a


def _answer(query: str, session_id: str, requested: Mode, ip: str, trace_id: str) -> Answer:
    why_not_real = None
    if requested == "real":
        why_not_real = REAL.acquire(ip)
        if why_not_real is None:
            tokens, retry_after, answered = config.TOKEN_BUDGET, None, False
            try:
                with hard.llm_mode(mock=False):
                    result = handle(query, session_id)
                # Provider-reported usage. If none was reported, charge the per-request cap.
                tokens = result.tokens_used if result.tokens_used or result.status in NO_LLM_STATUSES \
                    else config.TOKEN_BUDGET
                answered = True
                return Answer(result, "real", requested, None, tokens)
            except Exception as exc:  # quota, timeout, provider error: answer in mock instead
                retry_after = hard.provider_retry_after(exc)
                why_not_real = "the real LLM did not answer" + (
                    f" (rate limited; real mode paused for {math.ceil(retry_after)} s)" if retry_after
                    else f" ({type(exc).__name__})")
                log_event("real_mode_error", trace_id, error=type(exc).__name__, retry_after_s=retry_after)
            finally:
                _bound_sessions()
                REAL.release(tokens, retry_after, answered)
    with hard.llm_mode(mock=True):
        result = handle(query, session_id)
    _bound_sessions()
    note = f"Answered in mock mode: {why_not_real}." if why_not_real else None
    return Answer(result, "mock", requested, note, 0)


_sessions_lock = threading.Lock()


def _bound_sessions() -> None:
    """Session memory lives in this process (memory.py). Keep it bounded: at most
    max_sessions sessions (oldest dropped first) and max_history_messages each."""
    with _sessions_lock:
        for history in memory._SESSIONS.values():
            if len(history.messages) > SETTINGS.max_history_messages:
                del history.messages[:-SETTINGS.max_history_messages]
        while len(memory._SESSIONS) > SETTINGS.max_sessions:
            memory._SESSIONS.pop(next(iter(memory._SESSIONS)), None)


MAX_QUERY_CHARS = next(m.max_length for m in core.AskRequest.model_fields["query"].metadata
                       if getattr(m, "max_length", None))


class AskRequest(core.AskRequest):
    mode: Mode | None = Field(default=None, description="mock (default) or real; real is subject to a daily quota")


class AskResponse(core.AskResponse):
    mode: Mode = Field(description="the mode that produced this answer")
    mode_requested: Mode
    mode_note: str | None = Field(default=None, description="why the answer is not in the mode requested")
    llm_model: str | None = None
    traced: bool = Field(default=False, description="whether a Langfuse trace with this trace_id was recorded")


class WsMessage(core.WsMessage):
    mode: Mode | None = None


def to_response(a: Answer, trace_id: str, latency_ms: float) -> AskResponse:
    base = core.to_response(a.result, trace_id, latency_ms).model_dump()
    return AskResponse(**base, mode=a.mode, mode_requested=a.requested, mode_note=a.note,
                       llm_model=config.LLM_MODEL if a.mode == "real" else None, traced=a.traced)


# --- POST /ask -------------------------------------------------------------------------
@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest, request: Request) -> AskResponse:
    ip, tag = client(request.scope)
    request.state.log_fields = {"client": tag}
    if wait := ASK_LIMIT.hit(ip):
        request.state.log_fields["limited"] = "rate"
        raise HTTPException(429, f"too many requests: at most {SETTINGS.rate_limit_ask_per_minute} per minute",
                            headers=hard.retry_after_header(wait))
    if not BUSY.acquire(blocking=False):
        request.state.log_fields["limited"] = "busy"
        raise HTTPException(503, "the server is busy; try again in a few seconds", headers={"Retry-After": "5"})
    try:
        with Timer() as t:
            a = answer(req.query, req.session_id, req.mode, ip, request.state.trace_id)
    finally:
        BUSY.release()
    request.state.log_fields = {**core.pipeline_log_fields(a.result), "client": tag, **a.log_fields()}
    return to_response(a, request.state.trace_id, t.ms)


# --- POST /add-document: admin only in staging and production ---------------------------
@app.post("/add-document", response_model=core.AddDocumentResponse)
def add_document(req: core.AddDocumentRequest, request: Request,
                 authorization: str | None = Header(default=None)) -> core.AddDocumentResponse:
    """Adds or replaces a knowledge-base document. Anyone who can call this changes
    what the agent tells customers, so on a public URL it needs the admin token."""
    ip, tag = client(request.scope)
    protected = SETTINGS.is_deployed or SETTINGS.admin_token is not None

    def deny(status: int, reason: str, detail: str, headers: dict | None = None):
        request.state.log_fields = {"client": tag, "doc_id": req.doc_id, "admin": reason}
        log_event("admin_add_document", request.state.trace_id, outcome="denied", reason=reason,
                  client=tag, doc_id=req.doc_id)
        raise HTTPException(status, detail, headers=headers)

    if protected:
        if SETTINGS.admin_token is None:
            deny(403, "disabled", "adding documents is disabled on this deployment")
        if wait := ADMIN_FAILURES.peek(ip):
            deny(429, "too_many_failures", "too many failed attempts", hard.retry_after_header(wait))
        given = authorization[7:].strip() if authorization and authorization[:7].lower() == "bearer " else ""
        if not hmac.compare_digest(given.encode(), SETTINGS.admin_token.get_secret_value().encode()):
            ADMIN_FAILURES.hit(ip)
            deny(401, "bad_token", "a valid admin token is required", {"WWW-Authenticate": "Bearer"})
    response = core.add_document(req, request)
    request.state.log_fields.update(client=tag, admin="ok" if protected else "open (dev)")
    log_event("admin_add_document", request.state.trace_id, outcome="added", client=tag, doc_id=req.doc_id,
              authenticated=protected, chunks=response.chunks_indexed)
    return response


# --- WS /ws/chat/{session_id} ------------------------------------------------------------
SESSION_ID = re.compile(r"[\w-]{1,64}")  # the same rule as AskRequest.session_id
_ws_lock = threading.Lock()
_ws_open: dict[str, int] = {}  # open connections per client IP


@app.websocket("/ws/chat/{session_id}")
async def ws_chat(websocket: WebSocket, session_id: str) -> None:
    ip, tag = client(websocket.scope)
    refused = None
    if not SESSION_ID.fullmatch(session_id):
        refused = (1008, "invalid session id")
    elif not hard.origin_allowed(websocket.headers.get("origin"), websocket.headers.get("host"), SETTINGS.origins):
        refused = (1008, "origin not allowed")
    else:
        with _ws_lock:
            if sum(_ws_open.values()) >= SETTINGS.max_ws_connections:
                refused = (1013, "too many open connections")
            elif _ws_open.get(ip, 0) >= SETTINGS.max_ws_connections_per_ip:
                refused = (1013, "too many open connections from this client")
            else:
                _ws_open[ip] = _ws_open.get(ip, 0) + 1
    if refused:  # closing before accept() refuses the handshake (HTTP 403)
        log_event("ws_rejected", new_trace_id(), client=tag, reason=refused[1])
        await websocket.close(code=refused[0], reason=refused[1])
        return
    try:
        await _chat(websocket, session_id, ip, tag)
    finally:
        with _ws_lock:
            _ws_open[ip] -= 1
            if not _ws_open[ip]:
                del _ws_open[ip]


async def _chat(websocket: WebSocket, session_id: str, ip: str, tag: str) -> None:
    await websocket.accept()
    conn_id, turns, started = new_trace_id(), 0, time.monotonic()
    log_event("ws_connect", conn_id, session_id=session_id, client=tag)
    reason = "client disconnected"

    async def reply_error(trace_id: str, status: int, error: str, **extra) -> None:
        log_event("ws_message", trace_id, connection_id=conn_id, session_id=session_id, client=tag,
                  status_code=status, error=error)
        await websocket.send_json({"trace_id": trace_id, "error": error, **extra})

    try:
        while True:
            left = SETTINGS.ws_session_max_seconds - (time.monotonic() - started)
            idle = SETTINGS.ws_idle_timeout_seconds
            try:
                if left <= 0:
                    raise asyncio.TimeoutError
                raw = await asyncio.wait_for(websocket.receive_text(), timeout=min(idle, left))
            except asyncio.TimeoutError:
                reason = "idle timeout" if 0 < idle < left else "session time limit reached"
                await websocket.close(code=1000, reason=reason)
                break
            trace_id = new_trace_id()
            if wait := WS_LIMIT.hit(ip):
                await reply_error(trace_id, 429, f"too many messages: at most "
                                  f"{SETTINGS.rate_limit_ws_messages_per_minute} per minute",
                                  retry_after_s=math.ceil(wait))
                continue
            if len(raw.encode()) > SETTINGS.max_body_bytes:
                await reply_error(trace_id, 413, f"message larger than {SETTINGS.max_body_bytes} bytes")
                continue
            try:
                msg = WsMessage.model_validate(json.loads(raw))
            except (json.JSONDecodeError, ValidationError):
                await reply_error(trace_id, 422, 'send {"query": "...", "mode": "mock" or "real"}')
                continue
            if not BUSY.acquire(blocking=False):
                await reply_error(trace_id, 503, "the server is busy; try again in a few seconds", retry_after_s=5)
                continue
            try:
                with Timer() as t:  # crew runs are blocking: keep the event loop free
                    a = await run_in_threadpool(answer, msg.query, session_id, msg.mode, ip, trace_id,
                                                "ws message")
            finally:
                BUSY.release()
            turns += 1
            log_event("ws_message", trace_id, t.ms, connection_id=conn_id, turn=turns, status_code=200,
                      client=tag, **a.log_fields(), **core.pipeline_log_fields(a.result))
            await websocket.send_json(to_response(a, trace_id, t.ms).model_dump())
    except WebSocketDisconnect:
        pass
    except RuntimeError as exc:  # send after the client already dropped
        reason = f"client gone during send ({type(exc).__name__})"
    log_event("ws_disconnect", conn_id, session_id=session_id, client=tag, turns=turns, reason=reason,
              seconds=round(time.monotonic() - started, 1))


# --- warm-up and readiness ------------------------------------------------------------------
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


@app.get("/ready", tags=["operations"], summary="Readiness: index open, embedding model loaded, LLM settings present")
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
    if REAL.available:  # validated at startup; re-checked here so a /ready caller sees it
        checks["llm_settings"] = "ok" if os.environ.get(config.LLM_API_KEY_ENV, "").strip() else "missing API key"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ready" if ok else "not ready", "checks": checks,
                         "warm_up": {"attempts": _warm["attempts"], "seconds": _warm["seconds"]}},
                        status_code=200 if ok else 503)


@app.get("/version", tags=["operations"], summary="Build and runtime metadata")
def version() -> dict:
    return {
        "git_sha": SETTINGS.git_sha,
        "build_time": SETTINGS.build_time,
        "image_digest": SETTINGS.image_digest,
        "app_env": SETTINGS.app_env,
        "mode": DEFAULT_MODE,
        "real_mode_available": REAL.available,
        "llm_model": config.LLM_MODEL if REAL.available else None,
        "embedding_backend": config.EMBEDDING_BACKEND,
        "nli_advisory": config.NLI_ADVISORY,
        "python": platform.python_version(),
        "tracing": tracing.status(),
        "started_at": int(STARTED_AT),
    }


@app.get("/limits", tags=["operations"], summary="Public limits and today's real-LLM quota")
def limits(request: Request) -> dict:
    ip, _ = client(request.scope)
    return {
        "default_mode": DEFAULT_MODE,
        "real_mode": REAL.status(ip),
        "per_client": {"ask_per_minute": SETTINGS.rate_limit_ask_per_minute,
                       "ws_messages_per_minute": SETTINGS.rate_limit_ws_messages_per_minute,
                       "ws_connections": SETTINGS.max_ws_connections_per_ip},
        "max_query_chars": MAX_QUERY_CHARS,
        "max_body_bytes": SETTINGS.max_body_bytes,
        "ws_session_max_seconds": SETTINGS.ws_session_max_seconds,
        "ws_idle_timeout_seconds": SETTINGS.ws_idle_timeout_seconds,
    }


# --- the chat page (Phase 6) -------------------------------------------------------------
# Plain files from web/, no build step. The page calls GET /limits and POST /ask like any
# other client, so it gets the same rate limits, quota guard and logging.
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


@app.get("/", include_in_schema=False)
def chat_page() -> FileResponse:
    return FileResponse(os.path.join(WEB_DIR, "index.html"), media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


# Proxy-header diagnostic, NOT in production. Per-client limits key on the
# X-Forwarded-For entry TRUSTED_PROXY_HOPS from the end, which is only right if that
# matches the host's proxy chain. Render documents no client-IP header, so this shows
# the caller what actually arrives: their own address and the proxies', nothing else's.
FORWARDING_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "true-client-ip", "cf-connecting-ip",
                      "x-forwarded-proto", "cf-ray", "rndr-id")


@app.get("/debug/client", include_in_schema=False)
def debug_client(request: Request) -> dict:
    if SETTINGS.app_env == "production":
        raise HTTPException(status_code=404, detail="Not Found")
    ip, tag = client(request.scope)
    xff = request.headers.get("x-forwarded-for", "")
    return {
        "headers": {h: request.headers.get(h) for h in FORWARDING_HEADERS if request.headers.get(h) is not None},
        "x_forwarded_for_entries": [p.strip() for p in xff.split(",") if p.strip()],
        "asgi_client": (request.scope.get("client") or [None])[0],  # uvicorn --proxy-headers rewrites this
        "trusted_proxy_hops": SETTINGS.trusted_proxy_hops,
        "client_ip_used_for_limits": ip,
        "client_tag": tag,
    }
