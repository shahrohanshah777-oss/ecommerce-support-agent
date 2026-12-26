"""Tests for the deployment layer: settings validation, /ready and /version,
the ONNX embedding backend, the NLI_ADVISORY switch and LLM client timeouts.
None of these paths is used by the original demos (all defaults are unchanged)."""
import json
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

import config
import guardrails
from api.settings import ConfigError, Settings, load_settings
from rag import onnx_embedder

SECRET = "s3cr3t-value-that-must-never-be-echoed"


@pytest.fixture
def clean_env(monkeypatch):
    for var in ("APP_ENV", "MOCK_LLM", "EMBEDDING_BACKEND", "NLI_ADVISORY", "ADMIN_TOKEN",
                "LANGFUSE_SECRET_KEY", "LANGFUSE_PROJECT_ID", config.LLM_API_KEY_ENV):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


# --- settings ------------------------------------------------------------------
def test_default_settings_are_valid_dev_mock(clean_env):
    s = Settings()
    assert s.app_env == "dev" and s.is_mock and s.embedding_backend == "sentence-transformers"
    assert s.real_llm_daily_token_budget == 40_000


@pytest.mark.parametrize("value", ["yes", "1", "True ", "flase"])
def test_mock_llm_must_be_exactly_true_or_false(clean_env, value):
    clean_env.setenv("MOCK_LLM", value)
    if value.strip().lower() in ("true", "false"):
        assert Settings().mock_llm == value.strip().lower()
        return
    with pytest.raises(ConfigError, match="MOCK_LLM"):
        load_settings()


def test_real_mode_needs_the_api_key(clean_env):
    clean_env.setenv("MOCK_LLM", "false")
    with pytest.raises(ConfigError, match=config.LLM_API_KEY_ENV):
        load_settings()
    clean_env.setenv(config.LLM_API_KEY_ENV, SECRET)
    assert not load_settings().is_mock


def test_errors_never_echo_secret_values(clean_env):
    clean_env.setenv("ADMIN_TOKEN", "short-" + SECRET[:10])
    clean_env.setenv("LANGFUSE_SECRET_KEY", SECRET)  # project ID missing: also an error
    with pytest.raises(ConfigError) as exc:
        load_settings()
    message = str(exc.value)
    assert "ADMIN_TOKEN must be at least 32 characters" in message and "LANGFUSE" in message
    assert SECRET[:10] not in message and SECRET not in message


def test_secrets_are_hidden_in_repr(clean_env):
    s = Settings(admin_token=SECRET)
    assert SECRET not in repr(s) and s.admin_token.get_secret_value() == SECRET


def test_deployed_environments_require_the_onnx_backend(clean_env):
    clean_env.setenv("APP_ENV", "production")
    with pytest.raises(ConfigError, match="EMBEDDING_BACKEND=onnx"):
        load_settings()
    clean_env.setenv("EMBEDDING_BACKEND", "ONNX")
    assert load_settings().embedding_backend == "onnx"


# --- /ready and /version ---------------------------------------------------------
@pytest.fixture(scope="module")
def prod_client():
    from api.production import app

    client = TestClient(app)
    deadline = time.monotonic() + 120  # warm-up loads the embedding model in a thread
    while client.get("/ready").status_code != 200 and time.monotonic() < deadline:
        time.sleep(0.2)
    return client


def test_ready_reports_each_check(prod_client):
    r = prod_client.get("/ready")
    assert r.status_code == 200, r.json()
    assert r.json()["checks"] == {"index": "ok", "embedding_model": "ok"}


def test_version_reports_build_and_mode(prod_client):
    v = prod_client.get("/version").json()
    assert {"git_sha", "build_time", "image_digest", "app_env", "mode", "embedding_backend"} <= v.keys()
    assert v["mode"] == "mock" and v["llm_model"] is None


def test_health_is_unchanged(prod_client):
    body = prod_client.get("/health").json()
    assert set(body) == {"status", "mock_llm", "collections"} and body["status"] == "ok"


# --- the chat page (Phase 6) ---------------------------------------------------------
def test_chat_page_is_served_at_root_under_the_strict_csp(prod_client):
    r = prod_client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "unsafe-inline" not in csp and "cdn" not in csp
    html = r.text
    assert '<script src="/static/app.js" defer></script>' in html
    # The CSP forbids inline code: every <script> must load a file, and no inline styles.
    assert html.count("<script") == html.count("<script src=") == 1
    assert "<style" not in html and " style=" not in html and " on" + "click=" not in html
    assert 'href="/docs"' in html


def test_chat_page_assets_are_served(prod_client):
    js = prod_client.get("/static/app.js")
    css = prod_client.get("/static/style.css")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    # Server values are written with textContent only, so an answer cannot inject markup.
    assert "innerHTML" not in js.text and "insertAdjacentHTML" not in js.text and "eval(" not in js.text
    assert prod_client.get("/static/../api/settings.py").status_code == 404


def test_chat_page_is_not_in_the_api_schema(prod_client):
    paths = prod_client.get("/openapi.json").json()["paths"]
    assert "/" not in paths and not any(p.startswith("/static") for p in paths)


def test_ask_reports_whether_the_answer_was_traced(prod_client):
    r = prod_client.post("/ask", json={"query": "Can I cancel order NYK-1001?", "session_id": "web-test"})
    assert r.status_code == 200
    body = r.json()
    assert body["traced"] is False and body["mode"] == "mock"  # tracing is off in tests


# --- ONNX embedding backend -------------------------------------------------------
onnx_cached = all((onnx_embedder.snapshot_dir() / f).exists() for f in onnx_embedder.FILES)


@pytest.mark.skipif(not onnx_cached, reason="ONNX model not cached (python -m rag.onnx_embedder --download)")
def test_onnx_embeddings_match_the_torch_model():
    from rag.index import get_embedder

    texts = ["Return Window: Footwear can be returned within 15 days.", "Do you ship to Dubai?", ""]
    torch_vecs = get_embedder().encode(texts, normalize_embeddings=True)
    onnx_vecs = onnx_embedder.OnnxEmbedder(onnx_embedder.snapshot_dir(), threads=1, mem_arena=False).encode(texts)
    assert onnx_vecs.shape == torch_vecs.shape == (3, 384)
    assert np.abs(onnx_vecs - torch_vecs).max() < 1e-5


@pytest.mark.skipif(not onnx_cached, reason="ONNX model not cached")
def test_embedding_backend_switch_selects_onnx(monkeypatch):
    from rag import index

    monkeypatch.setattr(config, "EMBEDDING_BACKEND", "onnx")
    index.get_embedder.cache_clear()
    try:
        assert isinstance(index.get_embedder(), onnx_embedder.OnnxEmbedder)
    finally:
        index.get_embedder.cache_clear()


# --- NLI_ADVISORY=false ------------------------------------------------------------
def _semantic_check(answer, require_entailment):
    return guardrails.check_groundedness(
        answer=answer, intent="policy", top_similarity=0.8, threshold=0.34,
        context=["Footwear can be returned within 15 days of delivery."], allowed_sentences=[],
        semantic=True, query="return shoes", require_entailment=require_entailment)


def test_nli_off_keeps_the_numbers_check_and_never_loads_the_model(monkeypatch):
    monkeypatch.setattr(config, "NLI_ADVISORY", False)
    monkeypatch.setattr(guardrails, "get_nli", lambda: pytest.fail("NLI model must not load"))
    ok = _semantic_check("You can send shoes back within 15 days.", require_entailment=False)
    assert ok.passed and ok.entailment == {} and "NLI not run" in ok.reason
    bad = _semantic_check("You can send shoes back within 30 days.", require_entailment=False)
    assert not bad.passed and bad.unsupported == ["You can send shoes back within 30 days."]


def test_nli_off_fails_closed_when_entailment_is_required(monkeypatch):
    monkeypatch.setattr(config, "NLI_ADVISORY", False)
    monkeypatch.setattr(guardrails, "get_nli", lambda: pytest.fail("NLI model must not load"))
    assert not _semantic_check("You can send shoes back within 15 days.", require_entailment=True).passed


# --- LLM client timeouts ------------------------------------------------------------
def test_llm_timeout_is_passed_only_when_configured(monkeypatch):
    from llm import providers

    monkeypatch.setenv(config.LLM_API_KEY_ENV, "test-key")
    monkeypatch.setattr(config, "LLM_TIMEOUT_S", None)
    assert providers.crew_llm().timeout is None
    monkeypatch.setattr(config, "LLM_TIMEOUT_S", 60.0)
    assert providers.crew_llm().timeout == 60.0
    assert providers.autogen_client()._raw_config.get("timeout") == 60.0


def test_failed_warm_up_is_logged_and_retried_and_ready_reflects_the_real_state(prod_client, monkeypatch, tmp_path):
    import api.production as prod
    from rag import index

    log = tmp_path / "requests.jsonl"
    monkeypatch.setattr(config, "REQUEST_LOG", log)
    # Simulate a failed first warm-up while the model is not loaded yet.
    index.get_embedder.cache_clear()
    monkeypatch.setitem(prod._warm, "error", "RuntimeError: simulated")
    attempts = prod._warm["attempts"]
    r = prod_client.get("/ready")
    assert r.status_code == 503 and "simulated" in r.json()["checks"]["embedding_model"]
    deadline = time.monotonic() + 60  # the retry runs in the background
    while prod_client.get("/ready").status_code != 200 and time.monotonic() < deadline:
        time.sleep(0.2)
    assert prod_client.get("/ready").status_code == 200 and prod._warm["attempts"] == attempts + 1
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert any(e["event"] == "warm_up" and e["status"] == "ok" for e in events)


def test_concurrent_first_use_creates_one_chroma_client():
    import threading as th

    from rag import index

    index.get_client.cache_clear()
    seen = []
    workers = [th.Thread(target=lambda: seen.append(id(index.get_client()))) for _ in range(6)]
    [w.start() for w in workers]
    [w.join() for w in workers]
    assert len(set(seen)) == 1
