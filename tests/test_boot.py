"""api/boot.py: the port opens at once and answers "starting up" until the app is loaded."""

from __future__ import annotations

import os
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from api import boot

HTML = {"accept": "text/html,application/xhtml+xml"}


@pytest.fixture
def slow_app(monkeypatch):
    """A stand-in for api.production whose import finishes only when the test says so."""
    release = threading.Event()
    real = FastAPI()

    @real.get("/ready")
    def ready():
        return {"ok": True}

    def fake_import():
        release.wait(10)
        return real

    monkeypatch.setattr(boot, "_import_app", fake_import)
    monkeypatch.setattr(boot, "_state", {"app": None, "thread": None, "started": None})
    yield release
    release.set()


def wait_loaded(timeout=5.0):
    deadline = time.monotonic() + timeout
    while boot._state["app"] is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert boot._state["app"] is not None


def test_browser_gets_a_self_reloading_starting_page(slow_app):
    with TestClient(boot.app) as c:
        r = c.get("/", headers=HTML)
        assert r.status_code == 503
        assert r.headers["retry-after"] == str(boot.RETRY_AFTER_S)
        assert r.headers["cache-control"] == "no-store"
        assert "Starting up" in r.text and f'http-equiv="refresh" content="{boot.RETRY_AFTER_S}"' in r.text
        assert "<script" not in r.text and "style=" not in r.text  # the CSP allows neither inline
        assert r.headers["content-security-policy"].startswith("default-src 'self'")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert c.get("/static/style.css").status_code == 200  # the page's stylesheet


def test_api_callers_and_health_checks_get_503_json(slow_app):
    with TestClient(boot.app) as c:
        for path in ("/health", "/ready", "/version"):
            r = c.get(path)
            assert r.status_code == 503, path
            assert r.json()["starting"] is True
        r = c.post("/ask", json={"query": "hi", "session_id": "s"})
        assert r.status_code == 503 and r.headers["retry-after"] == str(boot.RETRY_AFTER_S)


def test_websocket_is_closed_while_starting(slow_app):
    with TestClient(boot.app) as c:
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/ws/chat/s") as ws:
                ws.receive_text()


def test_requests_go_to_the_real_app_once_loaded(slow_app):
    with TestClient(boot.app) as c:
        assert c.get("/ready").status_code == 503
        slow_app.set()
        wait_loaded()
        r = c.get("/ready")
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert "retry-after" not in r.headers  # the real app's response, not wrapped


def test_a_failed_import_stops_the_process(monkeypatch):
    exits = []

    def broken():
        raise RuntimeError("boom")

    monkeypatch.setattr(boot, "_import_app", broken)
    monkeypatch.setattr(boot, "_state", {"app": None, "thread": None, "started": None})
    monkeypatch.setattr(os, "_exit", lambda code: exits.append(code))
    boot.start()
    boot._state["thread"].join(5)
    assert exits == [1] and boot._state["app"] is None


def test_production_app_has_no_lifespan_handlers_to_forward():
    # boot answers the lifespan events itself; if api.production ever gains startup or
    # shutdown handlers, boot must forward them, and this test says so.
    from api.production import app

    assert not app.router.on_startup and not app.router.on_shutdown
    assert type(app.router.lifespan_context).__name__ == "_DefaultLifespan"


def test_the_image_runs_the_boot_entry_point():
    with open(os.path.join(os.path.dirname(__file__), "..", "deploy", "Dockerfile"), encoding="utf-8") as f:
        cmd = [line for line in f if line.startswith("CMD")]
    assert len(cmd) == 1 and "uvicorn api.boot:app" in cmd[0]
