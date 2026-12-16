"""Deployment settings: read from the environment only, validated once at startup.

The deployed entry point (api/production.py) calls load_settings() before it
serves anything; invalid configuration stops the process with a message that
names each bad variable. Error messages never echo values, so a malformed
secret can't end up in the host's logs.

Application behaviour still comes from config.py (MOCK_LLM, LLM_*, thresholds),
which reads the same environment variables; this module validates them strictly
and adds the settings that only the deployed service needs. Nothing in the
original demos or tests imports it.
"""
from __future__ import annotations

import os
import re
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

import config

_BOOL_WORDS = {"true", "false"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore", hide_input_in_errors=True)

    # --- environment and mode ---------------------------------------------------
    app_env: Literal["dev", "staging", "production"] = "dev"
    # Strict: config.py treats anything but "true" as real mode, so "yes" or "1"
    # would silently switch to the real LLM. Here they are rejected.
    mock_llm: str = "true"
    embedding_backend: Literal["sentence-transformers", "onnx"] = "sentence-transformers"
    nli_advisory: str = "true"

    # --- real-LLM mode (names of variables; the key itself is checked, never stored)
    llm_model: str = config.LLM_MODEL
    llm_base_url: str = config.LLM_BASE_URL
    llm_api_key_env: str = config.LLM_API_KEY_ENV
    llm_max_retries: int = Field(default=8, ge=0, le=10)
    llm_timeout_s: float | None = Field(default=None, gt=0, le=600)
    # Daily token budget for real-mode demo traffic, kept below Groq's 200,000
    # tokens/day so a release eval (~140,000) always has room (docs/deploy/decisions.md, P5).
    real_llm_daily_token_budget: int = Field(default=40_000, ge=0, le=200_000)

    # Real mode per request (P4): off unless the host turns it on. Staging leaves it
    # off, because staging and production share one Groq organisation quota.
    real_mode_available: str = "false"
    real_llm_requests_per_ip_per_day: int = Field(default=2, ge=0, le=100)

    # --- protection of the public service (Phase 2; docs/deploy/decisions.md) ----
    # Without ADMIN_TOKEN, /add-document is disabled in staging and production.
    admin_token: SecretStr | None = None
    rate_limit_ask_per_minute: int = Field(default=10, ge=1, le=600)
    rate_limit_ws_messages_per_minute: int = Field(default=10, ge=1, le=600)
    max_ws_connections: int = Field(default=20, ge=1, le=1000)
    max_ws_connections_per_ip: int = Field(default=3, ge=1, le=100)
    ws_session_max_seconds: int = Field(default=900, ge=10, le=86_400)
    ws_idle_timeout_seconds: int = Field(default=300, ge=5, le=3_600)
    max_body_bytes: int = Field(default=16_384, ge=1_024, le=1_048_576)
    max_concurrent_asks: int = Field(default=4, ge=1, le=64)
    max_sessions: int = Field(default=500, ge=10, le=100_000)
    max_history_messages: int = Field(default=20, ge=2, le=1_000)
    # How many proxies append to X-Forwarded-For in front of the app. 0: use the TCP
    # peer. 1 (Render): the entry the proxy appended, i.e. the last one. Never the
    # first entry, which the client can write itself.
    trusted_proxy_hops: int = Field(default=0, ge=0, le=5)
    # Extra origins allowed to call the API from a browser (comma-separated). The
    # service's own origin is always allowed; nothing else is by default.
    allowed_origins: str = ""

    # --- tracing (Phase 4, api/tracing.py): on only when the key and project ID are set ---
    # Langfuse's OTLP endpoint takes the project's secret key as a Bearer token plus the
    # project ID (langfuse.com/integrations/native/opentelemetry, checked 2026-12-14).
    langfuse_secret_key: SecretStr | None = None
    langfuse_project_id: str | None = None
    langfuse_otel_endpoint: str = "https://cloud.langfuse.com/api/public/otel/v1/traces"  # EU region
    trace_sample_mock: float = Field(default=1.0, ge=0.0, le=1.0)  # share of mock requests traced
    trace_daily_limit: int = Field(default=100, ge=0, le=100_000)  # mock traces per UTC day

    # --- build metadata, baked in by deploy/Dockerfile --------------------------
    git_sha: str = "unknown"
    build_time: str = "unknown"
    image_digest: str = "unknown"  # Render exposes no digest variable; set it on the service if wanted

    @field_validator("mock_llm", "nli_advisory", "real_mode_available")
    @classmethod
    def _strict_bool(cls, v: str) -> str:
        if v.strip().lower() not in _BOOL_WORDS:
            raise ValueError("must be exactly 'true' or 'false'")
        return v.strip().lower()

    @field_validator("embedding_backend", mode="before")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.strip().lower() if isinstance(v, str) else v

    @property
    def is_mock(self) -> bool:
        return self.mock_llm == "true"

    @property
    def is_deployed(self) -> bool:
        return self.app_env in ("staging", "production")

    @property
    def real_per_request(self) -> bool:
        return self.real_mode_available == "true"

    @property
    def origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.allowed_origins.split(",") if o.strip()]

    @model_validator(mode="after")
    def _consistent(self) -> "Settings":
        problems = []
        if not self.is_mock and not os.environ.get(self.llm_api_key_env, "").strip():
            problems.append(f"MOCK_LLM=false needs the API key in {self.llm_api_key_env}")
        if self.real_mode_available == "true" and not os.environ.get(self.llm_api_key_env, "").strip():
            problems.append(f"REAL_MODE_AVAILABLE=true needs the API key in {self.llm_api_key_env}")
        for origin in self.origins:
            if not origin.startswith(("https://", "http://")):
                problems.append("ALLOWED_ORIGINS entries must start with https:// or http://")
        if self.admin_token is not None and len(self.admin_token.get_secret_value()) < 32:
            problems.append("ADMIN_TOKEN must be at least 32 characters")
        if (self.langfuse_secret_key is None) != (not self.langfuse_project_id):
            problems.append("set both LANGFUSE_SECRET_KEY and LANGFUSE_PROJECT_ID, or neither")
        # https only; plain http just for a receiver on this machine (the CI attack test's sink)
        local = re.match(r"http://(localhost|127\.0\.0\.1|host\.docker\.internal)(:\d+)?/", self.langfuse_otel_endpoint)
        if not (self.langfuse_otel_endpoint.startswith("https://") or local):
            problems.append("LANGFUSE_OTEL_ENDPOINT must start with https://")
        if self.is_deployed and self.embedding_backend != "onnx":
            problems.append("staging/production images must use EMBEDDING_BACKEND=onnx (512 MB host)")
        if problems:
            raise ValueError("; ".join(problems))
        return self


class ConfigError(SystemExit):
    """Raised (as a clean process exit) when the environment is invalid."""


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        lines = []
        for err in exc.errors(include_input=False, include_url=False):
            where = ".".join(str(p) for p in err["loc"]).upper() or "configuration"
            lines.append(f"  - {where}: {err['msg']}")
        raise ConfigError("Invalid configuration, refusing to start:\n" + "\n".join(lines)) from None
