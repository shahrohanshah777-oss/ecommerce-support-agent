"""Deployment settings: read from the environment only, validated once at startup.

The deployed entry point (api/production.py) calls load_settings() before it
serves anything; invalid configuration stops the process with a message that
names each bad variable. Error messages never echo values, so a malformed
secret can't end up in the host's logs.

Application behaviour still comes from config.py (MOCK_LLM, LLM_*, thresholds),
which reads the same environment variables; this module validates them strictly
and adds the settings that only the deployed service needs. Nothing in the
graded demos or tests imports it.
"""
from __future__ import annotations

import os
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

    # --- protection of the public service (used from Phase 2) -------------------
    admin_token: SecretStr | None = None
    rate_limit_ask_per_minute: int = Field(default=10, ge=1, le=600)
    rate_limit_ws_messages_per_minute: int = Field(default=10, ge=1, le=600)
    max_ws_connections: int = Field(default=20, ge=1, le=1000)

    # --- tracing (Phase 4); both keys or neither -------------------------------
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"

    # --- build metadata, baked in by deploy/Dockerfile --------------------------
    git_sha: str = "unknown"
    build_time: str = "unknown"
    image_digest: str = "unknown"  # Render exposes no digest variable; set it on the service if wanted

    @field_validator("mock_llm", "nli_advisory")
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

    @model_validator(mode="after")
    def _consistent(self) -> "Settings":
        problems = []
        if not self.is_mock and not os.environ.get(self.llm_api_key_env, "").strip():
            problems.append(f"MOCK_LLM=false needs the API key in {self.llm_api_key_env}")
        if self.admin_token is not None and len(self.admin_token.get_secret_value()) < 32:
            problems.append("ADMIN_TOKEN must be at least 32 characters")
        if (self.langfuse_public_key is None) != (self.langfuse_secret_key is None):
            problems.append("set both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY, or neither")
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
