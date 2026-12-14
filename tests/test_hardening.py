"""Phase 2: every control that protects the public deployment (api/hardening.py,
api/production.py). The graded app (api/main.py) is not involved: its own tests
are unchanged and still pass.

Real-LLM mode is exercised with a stand-in for the pipeline that records the mode
it ran in, so these tests need no API key and spend no quota."""
import contextvars
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect

import config
from api import hardening as hard
from api.settings import ConfigError, load_settings
from pipeline import PipelineResult

ADMIN = "a" * 40


@pytest.fixture(scope="module")
def prod():
    import api.production as prod

    client = TestClient(prod.app)
    deadline = time.monotonic() + 120
    while client.get("/ready").status_code != 200 and time.monotonic() < deadline:
        time.sleep(0.2)
    return prod


@pytest.fixture
def api(prod, monkeypatch, tmp_path):
    """A client with fresh limits and quota, and the request log in a temp file."""
    monkeypatch.setattr(prod, "ASK_LIMIT", hard.RateLimiter(100, 60))
    monkeypatch.setattr(prod, "WS_LIMIT", hard.RateLimiter(100, 60))
    monkeypatch.setattr(prod, "ADMIN_FAILURES", hard.RateLimiter(5, 300))
    monkeypatch.setattr(prod, "BUSY", threading.BoundedSemaphore(4))
    monkeypatch.setattr(prod, "REAL", hard.RealModeGuard(False, 40_000, 2, config.TOKEN_BUDGET))
    monkeypatch.setattr(config, "REQUEST_LOG", tmp_path / "requests.jsonl")
    return TestClient(prod.app)


def events(name=None):
    lines = config.REQUEST_LOG.read_text(encoding="utf-8").splitlines() if config.REQUEST_LOG.exists() else []
    return [e for e in map(json.loads, lines) if name is None or e["event"] == name]


def fake_pipeline(seen: list, tokens: int = 5_000, fail_when_real: Exception | None = None):
    """Stands in for pipeline.handle: records the mode each call ran in."""

    def handle(query, session_id="default"):
        mock = config.MOCK_LLM
        seen.append(mock)
        if not mock and fail_when_real:
            raise fail_when_real
        return PipelineResult(session_id=session_id, status="answered", answer=f"answer ({'mock' if mock else 'real'})",
                              masked_query=query, tokens_used=0 if mock else tokens)

    return handle


# --- per-request mode ----------------------------------------------------------------
def test_mode_is_per_request_and_carried_into_copied_threads(prod):
    assert config.MOCK_LLM is True  # the process default is unchanged
    barrier, seen = threading.Barrier(2), {}

    def run(name, mock):
        with hard.llm_mode(mock=mock):
            barrier.wait()  # both requests in flight at the same time
            with ThreadPoolExecutor(1) as pool:  # CrewAI copies the context like this
                nested = pool.submit(contextvars.copy_context().run, lambda: config.MOCK_LLM).result()
            seen[name] = (config.MOCK_LLM, nested)

    threads = [threading.Thread(target=run, args=("real", False)), threading.Thread(target=run, args=("mock", True))]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert seen == {"real": (False, False), "mock": (True, True)}
    assert config.MOCK_LLM is True


def test_a_thread_without_the_request_context_falls_back_to_the_default_mock(prod):
    with hard.llm_mode(mock=False):
        with ThreadPoolExecutor(1) as pool:  # no copy_context: sees the process default
            assert pool.submit(lambda: config.MOCK_LLM).result() is True


def test_assigning_mock_llm_still_sets_the_process_default(prod, monkeypatch):
    monkeypatch.setattr(config, "MOCK_LLM", False)
    assert config.MOCK_LLM is False
    with hard.llm_mode(mock=True):
        assert config.MOCK_LLM is True


def test_cached_answers_are_kept_apart_per_mode(prod):
    from rag import generate

    generate.answer_cache.clear()
    query = "How many days do I get to return a home decor item?"
    first = generate.answer(query)
    key = (generate.normalize(generate.policy_query(query)), config.RECOMMENDED_COLLECTION, config.TOP_K)
    assert generate.answer_cache.get(key) is not None
    with hard.llm_mode(mock=False):
        assert generate.answer_cache.get(key) is None  # a real request never gets the mock answer
    assert generate.answer(query).answer == first.answer


# --- client identity -------------------------------------------------------------------
def scope(xff=None, peer="10.0.0.9"):
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return {"headers": headers, "client": (peer, 1234)}


def test_client_ip_uses_the_entry_the_proxy_appended_never_the_spoofable_first():
    assert hard.client_ip(scope("6.6.6.6, 203.0.113.7"), hops=1) == "203.0.113.7"
    assert hard.client_ip(scope("203.0.113.7"), hops=1) == "203.0.113.7"
    assert hard.client_ip(scope("1.1.1.1, 203.0.113.7, 10.1.1.1"), hops=2) == "203.0.113.7"
    assert hard.client_ip(scope("6.6.6.6"), hops=0) == "10.0.0.9"  # no proxy configured: the TCP peer
    assert hard.client_ip(scope(None), hops=1) == "10.0.0.9"
    assert hard.client_tag("203.0.113.7") == hard.client_tag("203.0.113.7") != hard.client_tag("203.0.113.8")
    assert "203.0.113.7" not in hard.client_tag("203.0.113.7")


# --- rate limiter ------------------------------------------------------------------------
def test_rate_limiter_sliding_window_and_bounded_memory():
    now = [0.0]
    rl = hard.RateLimiter(2, 60, max_keys=2, clock=lambda: now[0])
    assert rl.hit("a") == 0 and rl.hit("a") == 0
    assert rl.hit("a") == pytest.approx(60) and rl.peek("a") == pytest.approx(60)
    now[0] = 30
    assert rl.hit("b") == 0 and rl.hit("c") == 60  # full and nothing idle: refuse, don't grow
    now[0] = 60
    assert rl.hit("a") == 0  # the first event left the window
    now[0] = 200
    assert rl.hit("c") == 0  # idle keys were dropped to make room


# --- real-LLM quota guard ------------------------------------------------------------------
def test_real_mode_guard_budget_per_client_one_at_a_time_cooldown_and_daily_reset():
    day, now = ["2026-12-12"], [0.0]
    g = hard.RealModeGuard(True, daily_budget=20_000, per_ip_per_day=2, reserve=8_500,
                           today=lambda: day[0], clock=lambda: now[0])
    assert g.acquire("ip1") is None
    assert "in progress" in g.acquire("ip2")  # one real answer at a time
    g.release(6_000, answered=True)
    assert g.acquire("ip1") is None
    g.release(6_000, retry_after_s=30)
    assert "wait 30 s" in g.acquire("ip2")
    now[0] = 31
    assert "budget" in g.acquire("ip2")  # 8,000 left < 8,500 reserve
    day[0] = "2026-12-13"
    assert g.acquire("ip1") is None and g.status("ip1")["left_for_you_today"] == 1
    g.release(100)
    assert g.acquire("ip1") is None
    g.release(100)
    assert "today's 2 real-LLM answers" in g.acquire("ip1")
    assert "not enabled" in hard.RealModeGuard(False, 1, 1, 1).acquire("x")


class _Resp:
    def __init__(self, status, headers):
        self.status_code, self.headers = status, headers


class RateLimitError(Exception):
    pass


def test_provider_retry_after_is_found_through_wrapped_exceptions():
    inner = RateLimitError("429")
    inner.response = _Resp(429, {"retry-after": "17"})
    try:
        try:
            raise inner
        except RateLimitError as e:
            raise RuntimeError("crew failed") from e
    except RuntimeError as outer:
        assert hard.provider_retry_after(outer) == 17.0
    assert hard.provider_retry_after(RateLimitError("no header")) == 60.0
    assert hard.provider_retry_after(TimeoutError()) is None


# --- POST /ask ----------------------------------------------------------------------------------
def test_ask_defaults_to_mock_and_says_so(api):
    r = api.post("/ask", json={"query": "How many days do I get to return a home decor item?"})
    body = r.json()
    assert r.status_code == 200 and body["status"] == "answered"
    assert (body["mode"], body["mode_requested"], body["mode_note"], body["llm_model"]) == ("mock", "mock", None, None)
    log = events("http_request")[-1]
    assert log["mode"] == "mock" and len(log["client"]) == 12


def test_real_mode_when_not_enabled_answers_in_mock_and_explains(api):
    body = api.post("/ask", json={"query": "How many days do I get to return a home decor item?",
                                  "mode": "real"}).json()
    assert body["mode"] == "mock" and body["mode_requested"] == "real"
    assert "Answered in mock mode" in body["mode_note"] and "not enabled" in body["mode_note"]


def test_real_mode_runs_real_counts_tokens_and_enforces_the_per_client_cap(prod, api, monkeypatch):
    seen = []
    monkeypatch.setattr(prod, "handle", fake_pipeline(seen, tokens=5_000))
    monkeypatch.setattr(prod, "REAL", hard.RealModeGuard(True, 40_000, 1, config.TOKEN_BUDGET))
    first = api.post("/ask", json={"query": "q1", "mode": "real"}).json()
    assert (first["mode"], first["answer"], first["llm_model"]) == ("real", "answer (real)", config.LLM_MODEL)
    assert prod.REAL.tokens_used == 5_000 and seen == [False]
    second = api.post("/ask", json={"query": "q2", "mode": "real"}).json()
    assert second["mode"] == "mock" and "today's 1 real-LLM answers" in second["mode_note"]
    assert seen == [False, True]
    assert api.get("/limits").json()["real_mode"]["tokens_left_today"] == 35_000


def test_a_rate_limited_real_call_falls_back_to_mock_and_pauses_real_mode(prod, api, monkeypatch):
    err = RateLimitError("tokens per day")
    err.response = _Resp(429, {"retry-after": "120"})
    seen = []
    monkeypatch.setattr(prod, "handle", fake_pipeline(seen, fail_when_real=err))
    monkeypatch.setattr(prod, "REAL", hard.RealModeGuard(True, 40_000, 5, config.TOKEN_BUDGET))
    body = api.post("/ask", json={"query": "q", "mode": "real"}).json()
    assert body["mode"] == "mock" and "rate limited; real mode paused for 120 s" in body["mode_note"]
    assert seen == [False, True]
    assert prod.REAL.tokens_used == config.TOKEN_BUDGET  # unknown usage: charged the per-request cap
    again = api.post("/ask", json={"query": "q", "mode": "real"}).json()
    assert "asked us to wait" in again["mode_note"] and seen == [False, True, True]
    assert events("real_mode_error")[-1]["retry_after_s"] == 120.0


def test_ask_rate_limit_returns_429_with_retry_after(prod, api, monkeypatch):
    monkeypatch.setattr(prod, "ASK_LIMIT", hard.RateLimiter(2, 60))
    monkeypatch.setattr(prod, "handle", fake_pipeline([]))
    codes = [api.post("/ask", json={"query": "q"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    r = api.post("/ask", json={"query": "q"})
    assert int(r.headers["retry-after"]) >= 1 and events("http_request")[-1]["limited"] == "rate"


def test_spoofed_forwarded_for_does_not_escape_the_limit(prod, api, monkeypatch):
    monkeypatch.setattr(prod.SETTINGS, "trusted_proxy_hops", 1)
    monkeypatch.setattr(prod, "ASK_LIMIT", hard.RateLimiter(2, 60))
    monkeypatch.setattr(prod, "handle", fake_pipeline([]))
    codes = [api.post("/ask", json={"query": "q"},
                      headers={"X-Forwarded-For": f"10.9.9.{i}, 203.0.113.7"}).status_code for i in range(3)]
    assert codes == [200, 200, 429]


def test_busy_server_returns_503(prod, api, monkeypatch):
    monkeypatch.setattr(prod, "BUSY", threading.BoundedSemaphore(1))
    prod.BUSY.acquire()
    r = api.post("/ask", json={"query": "q"})
    assert r.status_code == 503 and r.headers["retry-after"] == "5"


def test_body_size_limits(api):
    big = json.dumps({"query": "x" * 20_000})
    assert api.post("/ask", content=big, headers={"content-type": "application/json"}).status_code == 413
    chunked = api.post("/ask", content=iter([b'{"query": "q"}']), headers={"content-type": "application/json"})
    assert chunked.status_code == 411
    assert events("http_request")[-1]["status_code"] == 411  # still logged


def test_security_headers_and_cross_origin_requests(api):
    r = api.get("/version")
    for header in ("x-content-type-options", "x-frame-options", "referrer-policy", "content-security-policy"):
        assert header in r.headers
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "cdn.jsdelivr.net" in api.get("/docs").headers["content-security-policy"]
    pre = api.options("/ask", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in pre.headers


# --- POST /add-document ------------------------------------------------------------------
DOC = {"doc_id": "99_test_doc", "title": "Test policy", "text": "This is a test policy document text."}


def test_add_document_is_disabled_when_deployed_without_a_token(prod, api, monkeypatch):
    monkeypatch.setattr(prod.SETTINGS, "app_env", "production")
    monkeypatch.setattr(prod.SETTINGS, "admin_token", None)
    r = api.post("/add-document", json=DOC)
    assert r.status_code == 403
    assert {"outcome": "denied", "reason": "disabled"}.items() <= events("admin_add_document")[-1].items()


def test_add_document_needs_the_admin_token_and_limits_guessing(prod, api, monkeypatch):
    monkeypatch.setattr(prod.SETTINGS, "app_env", "production")
    monkeypatch.setattr(prod.SETTINGS, "admin_token", SecretStr(ADMIN))
    added = []
    monkeypatch.setattr(prod.graded, "add_document",
                        lambda req, request: added.append(req.doc_id) or prod.graded.AddDocumentResponse(
                            trace_id="t", doc_id=req.doc_id, sentences=1, chunks_indexed={"x": 1}))
    assert api.post("/add-document", json=DOC).status_code == 401
    assert api.post("/add-document", json=DOC, headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = api.post("/add-document", json=DOC, headers={"Authorization": f"Bearer {ADMIN}"})
    assert ok.status_code == 200 and added == ["99_test_doc"]
    for _ in range(3):
        api.post("/add-document", json=DOC, headers={"Authorization": "Bearer wrong"})
    locked = api.post("/add-document", json=DOC, headers={"Authorization": f"Bearer {ADMIN}"})
    assert locked.status_code == 429  # 5 failures: even the right token waits
    outcomes = [(e["outcome"], e.get("reason")) for e in events("admin_add_document")]
    assert outcomes[:3] == [("denied", "bad_token"), ("denied", "bad_token"), ("added", None)]
    assert ADMIN not in config.REQUEST_LOG.read_text(encoding="utf-8")


# --- WebSocket ---------------------------------------------------------------------------------
def test_ws_answers_with_mode_and_rate_limits_messages(prod, api, monkeypatch):
    monkeypatch.setattr(prod, "WS_LIMIT", hard.RateLimiter(1, 60))
    with api.websocket_connect("/ws/chat/s1") as ws:
        ws.send_text(json.dumps({"query": "How many days do I get to return a home decor item?", "mode": "real"}))
        first = ws.receive_json()
        assert first["status"] == "answered" and first["mode"] == "mock" and "not enabled" in first["mode_note"]
        ws.send_text(json.dumps({"query": "again"}))
        limited = ws.receive_json()
        assert "too many messages" in limited["error"] and limited["retry_after_s"] >= 1


def test_ws_refuses_other_origins_bad_session_ids_and_too_many_connections(prod, api, monkeypatch):
    for path, headers in (("/ws/chat/s1", {"origin": "https://evil.example"}), ("/ws/chat/bad id", {})):
        with pytest.raises(WebSocketDisconnect) as exc:
            with api.websocket_connect(path, headers=headers):
                pass
        assert exc.value.code == 1008
    monkeypatch.setattr(prod.SETTINGS, "max_ws_connections_per_ip", 1)
    with api.websocket_connect("/ws/chat/s1", headers={"origin": "http://testserver"}):
        with pytest.raises(WebSocketDisconnect) as exc:
            with api.websocket_connect("/ws/chat/s2"):
                pass
        assert exc.value.code == 1013
    with api.websocket_connect("/ws/chat/s3"):  # the slot was released
        pass
    assert {e["reason"] for e in events("ws_rejected")} == {
        "origin not allowed", "invalid session id", "too many open connections from this client"}


def test_ws_idle_connections_are_closed(prod, api, monkeypatch):
    monkeypatch.setattr(prod.SETTINGS, "ws_idle_timeout_seconds", 1)
    with api.websocket_connect("/ws/chat/idle") as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code == 1000
    assert events("ws_disconnect")[-1]["reason"] == "idle timeout"


# --- session memory bounds -----------------------------------------------------------------------
def test_session_memory_is_bounded(prod, monkeypatch):
    import memory

    monkeypatch.setattr(prod.SETTINGS, "max_sessions", 3)
    monkeypatch.setattr(prod.SETTINGS, "max_history_messages", 4)
    monkeypatch.setattr(memory, "_SESSIONS", {})
    for i in range(5):
        h = memory.get_session_history(f"s{i}")
        for j in range(6):
            h.add_user_message(f"m{j}")
    prod._bound_sessions()
    assert list(memory._SESSIONS) == ["s2", "s3", "s4"]
    assert [m.content for m in memory._SESSIONS["s4"].messages] == ["m2", "m3", "m4", "m5"]


# --- endpoints and settings -----------------------------------------------------------------
def test_limits_and_version_report_real_mode(api):
    limits = api.get("/limits").json()
    assert limits["default_mode"] == "mock" and limits["max_query_chars"] == 2000
    assert limits["real_mode"]["available"] is False and limits["real_mode"]["left_for_you_today"] == 2
    assert api.get("/version").json()["real_mode_available"] is False


def test_settings_for_real_mode_and_origins(monkeypatch):
    for var in ("MOCK_LLM", config.LLM_API_KEY_ENV, "ALLOWED_ORIGINS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("REAL_MODE_AVAILABLE", "true")
    with pytest.raises(ConfigError, match="REAL_MODE_AVAILABLE=true needs the API key"):
        load_settings()
    monkeypatch.setenv(config.LLM_API_KEY_ENV, "k" * 20)
    assert load_settings().real_per_request
    monkeypatch.setenv("ALLOWED_ORIGINS", "evil.example")
    with pytest.raises(ConfigError, match="ALLOWED_ORIGINS"):
        load_settings()


# --- proxy-header diagnostic (not in production) ---------------------------------------------
def test_debug_client_shows_the_forwarding_chain_outside_production(prod, api, monkeypatch):
    monkeypatch.setattr(prod.SETTINGS, "app_env", "staging")
    monkeypatch.setattr(prod.SETTINGS, "trusted_proxy_hops", 2)
    r = api.get("/debug/client", headers={"X-Forwarded-For": "203.0.113.9, 198.51.100.1, 192.0.2.7"})
    body = r.json()
    assert r.status_code == 200
    assert body["x_forwarded_for_entries"] == ["203.0.113.9", "198.51.100.1", "192.0.2.7"]
    assert body["client_ip_used_for_limits"] == "198.51.100.1"  # 2nd from the end


def test_debug_client_does_not_exist_in_production(prod, api, monkeypatch):
    monkeypatch.setattr(prod.SETTINGS, "app_env", "production")
    assert api.get("/debug/client").status_code == 404


# --- email addresses in production logs (on top of the graded masking) --------------------
def test_production_logs_mask_emails(api):
    api.post("/ask", json={"query": "I am priya.sharma@example.com, phone 9876543210. Can I cancel order NYK-1001?",
                           "session_id": "email-log"})
    line = json.dumps(events("http_request")[-1])
    assert "priya.sharma@example.com" not in line and "9876543210" not in line
    assert "[EMAIL]" in line and "[PHONE]" in line and "NYK-1001" in line


def test_email_masking_leaves_other_text_alone():
    assert hard.mask_emails("write to a.b+c@mail.example.co.in or call") == "write to [EMAIL] or call"
    assert hard.mask_emails("order NYK-1001 for Rs 1499 @ 5pm") == "order NYK-1001 for Rs 1499 @ 5pm"
