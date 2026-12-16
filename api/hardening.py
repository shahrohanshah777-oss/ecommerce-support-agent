"""Building blocks that protect the public deployment (Phase 2). Used only by
api/production.py; the original app (api/main.py) and its demos never import this.

  * per-request LLM mode: `config.MOCK_LLM` becomes a context variable, so one
    request can run in real mode while others run in mock at the same time;
  * per-mode answer cache keys, so a mock answer is never served as a real one;
  * client identity behind a proxy that cannot be spoofed with X-Forwarded-For;
  * a sliding-window rate limiter;
  * the real-LLM quota guard (daily token budget, per-IP cap, one at a time,
    cool-down after Groq's 429);
  * ASGI middleware: request body size limit and security headers.
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import math
import re
import secrets
import threading
import time
import types
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

import config

# --- per-request LLM mode ---------------------------------------------------------
# Every LLM call site reads `config.MOCK_LLM` at the moment it runs (crew, Autogen
# review, RAG generator, groundedness check). Python lets a module's class be
# swapped for a subclass with properties (language reference, "Customizing module
# attribute access"), so `config.MOCK_LLM` can read a context variable. Each
# request sets it for itself; threads that CrewAI or asyncio start copy it.
# Anything that does not see a request's value sees the process default, which
# in the deployed image is mock: a mix-up can only ever fall back to mock.
_REQUEST_MOCK_LLM: contextvars.ContextVar[bool | None] = contextvars.ContextVar("mock_llm", default=None)


class _ModeAwareConfig(types.ModuleType):
    @property
    def MOCK_LLM(self) -> bool:  # noqa: N802 (keeps config's name)
        value = _REQUEST_MOCK_LLM.get()
        return self.__dict__["_PROCESS_MOCK_LLM"] if value is None else value

    @MOCK_LLM.setter
    def MOCK_LLM(self, value: bool) -> None:  # noqa: N802
        # Assignments (tests, demos) change the process default, as before.
        self.__dict__["_PROCESS_MOCK_LLM"] = value


def install_per_request_mode() -> None:
    if isinstance(config, _ModeAwareConfig):
        return
    config.__dict__["_PROCESS_MOCK_LLM"] = config.__dict__.pop("MOCK_LLM")
    config.__class__ = _ModeAwareConfig


@contextmanager
def llm_mode(mock: bool) -> Iterator[None]:
    token = _REQUEST_MOCK_LLM.set(mock)
    try:
        yield
    finally:
        _REQUEST_MOCK_LLM.reset(token)


class ModeKeyedCache:
    """Wraps rag.cache.AnswerCache: the same bounded store, with the mode in every
    key. Without it a cached mock answer would be returned to a real-mode request."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    @staticmethod
    def _key(key: tuple) -> tuple:
        return ("mock" if config.MOCK_LLM else "real", *key)

    def get(self, key: tuple) -> Any | None:
        return self.inner.get(self._key(key))

    def put(self, key: tuple, value: Any) -> None:
        self.inner.put(self._key(key), value)

    def clear(self) -> None:
        self.inner.clear()

    def stats(self) -> dict:
        return self.inner.stats()


def install_mode_keyed_cache() -> None:
    import rag.cache
    import rag.generate
    import rag.index

    if isinstance(rag.generate.answer_cache, ModeKeyedCache):
        return
    wrapped = ModeKeyedCache(rag.cache.answer_cache)
    rag.generate.answer_cache = wrapped  # get/put
    rag.index.answer_cache = wrapped  # clear() after the index changes


# --- client identity ----------------------------------------------------------------
def client_ip(scope: dict, hops: int) -> str:
    """The client's IP. Behind `hops` proxies that each append to X-Forwarded-For,
    the client is the entry `hops` places from the end. The first entry is never
    used: the client can write it (uvicorn's --forwarded-allow-ips='*' does use it,
    which is why this does not rely on scope["client"] when a proxy is configured)."""
    if hops > 0:
        for name, value in scope.get("headers", []):
            if name == b"x-forwarded-for":
                parts = [p.strip() for p in value.decode("latin-1").split(",") if p.strip()]
                if parts:
                    return parts[-hops] if len(parts) >= hops else parts[0]
    client = scope.get("client")
    return client[0] if client else "unknown"


_TAG_KEY = secrets.token_bytes(32)  # new every process: tags can't be reversed or linked across restarts


def client_tag(ip: str) -> str:
    """A short pseudonym for logs: links one client's requests without storing its IP."""
    return hmac.new(_TAG_KEY, ip.encode(), hashlib.sha256).hexdigest()[:12]


# --- rate limiting --------------------------------------------------------------------
class RateLimiter:
    """At most `limit` events per `window_s` seconds per key (sliding window).
    Memory is bounded: at most `max_keys` keys, idle ones are dropped."""

    def __init__(self, limit: int, window_s: float, max_keys: int = 10_000,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.limit, self.window_s, self.max_keys, self.clock = limit, window_s, max_keys, clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _wait(self, q: deque[float], now: float) -> float:
        while q and now - q[0] >= self.window_s:
            q.popleft()
        return 0.0 if len(q) < self.limit else max(0.1, self.window_s - (now - q[0]))

    def peek(self, key: str) -> float:
        """Seconds until `key` may act again, without counting an event."""
        with self._lock:
            q = self._hits.get(key)
            return 0.0 if q is None else self._wait(q, self.clock())

    def hit(self, key: str) -> float:
        """Count one event. Returns 0 if allowed, else the seconds to wait."""
        now = self.clock()
        with self._lock:
            q = self._hits.get(key)
            if q is None:
                if len(self._hits) >= self.max_keys:
                    for k in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.window_s]:
                        del self._hits[k]
                if len(self._hits) >= self.max_keys:  # still full: refuse rather than grow
                    return self.window_s
                q = self._hits[key] = deque()
            wait = self._wait(q, now)
            if not wait:
                q.append(now)
            return wait


def retry_after_header(seconds: float) -> dict[str, str]:
    return {"Retry-After": str(max(1, math.ceil(seconds)))}


# --- real-LLM quota guard -----------------------------------------------------------
def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class RealModeGuard:
    """Decides whether a request may use the real LLM, and accounts for it.

    The budget is kept in memory and resets at 00:00 UTC. It also resets when the
    process restarts (Render's free instance sleeps after 15 idle minutes): a
    documented, accepted gap (docs/deploy/decisions.md, Phase 2). Groq's own
    daily limit still applies, and when it is hit the request falls back to mock.
    """

    def __init__(self, available: bool, daily_budget: int, per_ip_per_day: int, reserve: int,
                 today: Callable[[], str] = _today, clock: Callable[[], float] = time.monotonic,
                 max_ips: int = 10_000) -> None:
        self.available, self.daily_budget, self.per_ip_per_day = available, daily_budget, per_ip_per_day
        self.reserve, self.today, self.clock, self.max_ips = reserve, today, clock, max_ips
        self._lock = threading.Lock()
        self.day = today()
        self.tokens_used = 0
        self.real_answers = 0
        self.per_ip: dict[str, int] = {}
        self.busy = False
        self.cooldown_until = 0.0

    def _roll(self) -> None:
        if (day := self.today()) != self.day:
            self.day, self.tokens_used, self.real_answers, self.per_ip = day, 0, 0, {}

    def tokens_left(self) -> int:
        return max(0, self.daily_budget - self.tokens_used)

    def acquire(self, ip: str) -> str | None:
        """None if this request may use the real LLM (and it is now counted),
        otherwise the reason it may not, worded for the customer."""
        with self._lock:
            self._roll()
            if not self.available:
                return "real-LLM mode is not enabled on this server"
            if self.busy:
                return ("another real-LLM answer is in progress; they run one at a time "
                        "to stay within the free tier's tokens per minute")
            if (wait := self.cooldown_until - self.clock()) > 0:
                return f"the real LLM's provider asked us to wait {math.ceil(wait)} s (rate limit)"
            if self.tokens_left() < self.reserve:
                return (f"today's real-LLM budget ({self.daily_budget:,} tokens) is used up; "
                        "it resets at 00:00 UTC")
            used = self.per_ip.get(ip, 0)
            if used >= self.per_ip_per_day:
                return f"you have used today's {self.per_ip_per_day} real-LLM answers; they reset at 00:00 UTC"
            if ip not in self.per_ip and len(self.per_ip) >= self.max_ips:
                return "too many different clients used real-LLM mode today"
            self.per_ip[ip] = used + 1
            self.busy = True
            return None

    def release(self, tokens: int, retry_after_s: float | None = None, answered: bool = False) -> None:
        with self._lock:
            self._roll()
            self.tokens_used += tokens
            self.real_answers += int(answered)
            self.busy = False
            if retry_after_s:
                self.cooldown_until = max(self.cooldown_until, self.clock() + retry_after_s)

    def status(self, ip: str | None = None) -> dict:
        with self._lock:
            self._roll()
            out = {"available": self.available, "day_utc": self.day,
                   "daily_token_budget": self.daily_budget, "tokens_left_today": self.tokens_left(),
                   "real_answers_today": self.real_answers, "per_client_per_day": self.per_ip_per_day,
                   "busy": self.busy,
                   "cooldown_s": max(0, math.ceil(self.cooldown_until - self.clock()))}
            if ip is not None:
                out["left_for_you_today"] = max(0, self.per_ip_per_day - self.per_ip.get(ip, 0))
            return out


def provider_retry_after(exc: BaseException) -> float | None:
    """Seconds from a provider's `retry-after` header (Groq sends it on 429), found
    anywhere in the exception chain (CrewAI and Autogen wrap the SDK's errors).
    A 429 without the header still pauses real mode for 60 s."""
    seen: set[int] = set()
    current: BaseException | None = exc
    rate_limited = False
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        response = getattr(current, "response", None)
        if getattr(response, "status_code", None) == 429 or type(current).__name__ == "RateLimitError":
            rate_limited = True
        headers = getattr(response, "headers", None)
        if headers is not None and headers.get("retry-after"):
            try:
                return float(headers["retry-after"])
            except ValueError:
                pass
        current = current.__cause__ or current.__context__
    return 60.0 if rate_limited else None


# --- ASGI middleware -------------------------------------------------------------------
class BodySizeLimit:
    """Rejects request bodies larger than `max_bytes` before they are read:
    413 if Content-Length is too large, 411 for a body without Content-Length
    (chunked uploads), 400 for a malformed Content-Length. Uvicorn itself stops
    reading at Content-Length, so the declared size is the real ceiling."""

    def __init__(self, app, max_bytes: int) -> None:
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "http" and scope["method"] in ("POST", "PUT", "PATCH"):
            headers = dict(scope["headers"])
            length = headers.get(b"content-length")
            problem = None
            if length is None:
                if b"transfer-encoding" in headers:
                    problem = (411, "Content-Length is required")
            elif not length.isdigit():
                problem = (400, "invalid Content-Length")
            elif int(length) > self.max_bytes:
                problem = (413, f"request body larger than {self.max_bytes} bytes")
            if problem:
                await _send_json(send, problem[0], {"detail": problem[1]})
                return
        await self.app(scope, receive, send)


async def _send_json(send, status: int, body: dict) -> None:
    import json

    payload = json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(payload)).encode())]})
    await send({"type": "http.response.body", "body": payload})


# The API and the chat page (Phase 6) load nothing from other origins. Swagger UI
# (/docs) and ReDoc load their scripts from jsDelivr, so they get their own policy.
CSP_DEFAULT = ("default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
               "frame-ancestors 'none'; form-action 'self'")
CSP_DOCS = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.redoc.ly; "
            "font-src 'self' https://fonts.gstatic.com; worker-src 'self' blob:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")


class SecurityHeaders:
    def __init__(self, app, hsts: bool) -> None:
        self.app, self.hsts = app, hsts

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        docs = scope["path"] in ("/docs", "/redoc", "/docs/oauth2-redirect")
        extra = [
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"cross-origin-opener-policy", b"same-origin"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=()"),
            (b"content-security-policy", (CSP_DOCS if docs else CSP_DEFAULT).encode()),
        ]
        if self.hsts:  # only where the service is reached over HTTPS (Render terminates TLS)
            extra.append((b"strict-transport-security", b"max-age=31536000"))

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                names = {k.lower() for k, _ in message.get("headers", [])}
                message["headers"] = list(message.get("headers", [])) + [h for h in extra if h[0] not in names]
            await send(message)

        await self.app(scope, receive, send_with_headers)


def origin_allowed(origin: str | None, host: str | None, allowed: list[str]) -> bool:
    """For WebSockets, which browsers open from any site (CORS does not apply):
    no Origin header (a non-browser client) or the service's own origin, or one
    listed in ALLOWED_ORIGINS."""
    if not origin:
        return True
    origin = origin.rstrip("/")
    return origin in allowed or (host is not None and origin in (f"https://{host}", f"http://{host}"))


# --- email addresses ------------------------------------------------------------------
# The original mask_pii (guardrails.py) masks phone and card numbers only. Text that
# leaves the production process (logs on stdout, traces) also has email addresses
# masked; the original masking, its logs and the transcripts are unchanged.
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
EMAIL_TOKEN = "[EMAIL]"


def mask_emails(text: str) -> str:
    return _EMAIL.sub(EMAIL_TOKEN, text)


def install_email_masking_in_logs() -> None:
    """Every string observability.log_event writes goes through observability._scrub
    (the original mask_pii); add email masking on top, in this process only."""
    import observability

    base_scrub = observability._scrub
    if getattr(base_scrub, "_masks_emails", False):
        return

    def scrub(value):
        if isinstance(value, str):
            return mask_emails(base_scrub(value))
        return base_scrub(value)  # dicts and lists recurse through observability._scrub, i.e. here

    scrub._masks_emails = True
    observability._scrub = scrub

