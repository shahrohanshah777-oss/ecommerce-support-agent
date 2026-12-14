"""Phase 4: per-request tracing to Langfuse over OpenTelemetry. Off unless configured.

How it works, in four parts:

1. **Exporter.** The OpenTelemetry SDK and its OTLP/HTTP exporter are already in the
   image (CrewAI and Chroma depend on them), so no Langfuse package is needed. Spans
   go to Langfuse's OTLP endpoint with the project's secret key as a Bearer token
   (langfuse.com/integrations/native/opentelemetry, checked 2026-12-14). Export runs
   on a background thread (BatchSpanProcessor), so a slow or unreachable Langfuse
   never delays an answer; failed exports are only counted (`status()`).

2. **One trace per request.** `request_trace()` opens the root span. Its trace ID is
   the request's own `trace_id`, the one in the JSON logs and the API response, so a
   log line leads straight to its Langfuse trace.

3. **A span per pipeline stage.** `instrument()` wraps the stage functions in place
   (pipeline, memory, crew agents and tools, retrieval, Autogen review, groundedness
   check, every LLM call) instead of editing the graded modules. A wrapper does work
   only inside a sampled request; otherwise it calls straight through.

4. **Privacy and the free plan.** Spans carry the PII-masked query only, never
   answers, retrieved text or order records. Mock traffic is sampled and the number
   of traces per day is capped (TRACE_SAMPLE_MOCK, TRACE_DAILY_LIMIT; arithmetic in
   docs/deploy/decisions.md). Real-mode requests are always traced.

config.py sets OTEL_SDK_DISABLED=true so no library sends telemetry anywhere. That
switch stays on for everything else: only this module's own TracerProvider is built
without it, and CrewAI's and Chroma's telemetry have their own off switches.
"""
from __future__ import annotations

import contextvars
import functools
import hashlib
import hmac
import inspect
import json
import os
import random
import re
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

# The graded mask_pii covers phone and card numbers only. Traces leave this process, so
# email addresses are masked as well, on top (the graded masking itself is unchanged).
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def trace_text(masked: str) -> str:
    return _EMAIL.sub("[EMAIL]", masked)


# USD per 1M tokens, Groq on-demand, console.groq.com/docs/model/openai/gpt-oss-120b,
# checked 2026-12-14. The free tier costs $0: these give an ESTIMATE at paid rates.
GROQ_PRICE_USD_PER_M = {"openai/gpt-oss-120b": {"input": 0.33, "output": 0.71}}

_tracer = None  # set by configure(); None means tracing is off
_provider = None
_settings: dict[str, Any] = {}
_next_trace_id: contextvars.ContextVar[int | None] = contextvars.ContextVar("next_trace_id", default=None)
_uncached: contextvars.ContextVar[list | None] = contextvars.ContextVar("rag_uncached", default=None)
# This module's own "current span". Not OpenTelemetry's shared current context: Autogen
# puts placeholder spans there, which would hide our request or orphan our spans.
_current: contextvars.ContextVar[Any] = contextvars.ContextVar("tracing_current", default=None)
_lock = threading.Lock()
_stats = {"day": "", "traced_today": 0, "sampled_out": 0, "capped": 0, "exported_batches": 0, "failed_batches": 0}
_SESSION_KEY = secrets.token_bytes(32)  # new every process: session tags can't be reversed


# --- setup ------------------------------------------------------------------------------
def configure(*, secret_key: str | None, project_id: str | None, endpoint: str, environment: str,
              release: str, sample_mock: float, daily_limit: int, exporter=None) -> bool:
    """Start exporting if both the key and the project ID are set. Returns whether on.
    `exporter` replaces the OTLP exporter (tests pass an in-memory one)."""
    global _tracer, _provider
    if not (secret_key and project_id) and exporter is None:
        return False
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult
    from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

    class RequestIds(RandomIdGenerator):
        """The root span takes the request's trace_id instead of a random one."""

        def generate_trace_id(self) -> int:
            return _next_trace_id.get() or super().generate_trace_id()

    class CountingExporter(OTLPSpanExporter):
        def export(self, spans):
            result = super().export(spans)
            with _lock:
                _stats["exported_batches" if result == SpanExportResult.SUCCESS else "failed_batches"] += 1
            return result

    exporter = exporter or CountingExporter(
        endpoint=endpoint, timeout=10,
        headers={"Authorization": f"Bearer {secret_key}", "langfuse-project-id": project_id,
                 "x-langfuse-ingestion-version": "4"})  # v4: no ingestion delay
    saved = os.environ.pop("OTEL_SDK_DISABLED", None)  # for this provider only, see the docstring
    try:
        _provider = TracerProvider(resource=Resource.create({"service.name": "nykaa-support-agent"}),
                                   id_generator=RequestIds())
    finally:
        if saved is not None:
            os.environ["OTEL_SDK_DISABLED"] = saved
    _provider.add_span_processor(BatchSpanProcessor(exporter, max_queue_size=512, export_timeout_millis=10_000))
    _tracer = _provider.get_tracer("nykaa-support-agent")
    _settings.update(environment=environment, release=release, sample_mock=sample_mock, daily_limit=daily_limit,
                     endpoint=endpoint)
    instrument()
    return True


def status() -> dict:
    with _lock:
        return {"enabled": _tracer is not None, **({k: v for k, v in _settings.items() if k != "endpoint"}),
                **_stats}


# --- sampling -----------------------------------------------------------------------------
def _sample(mode_requested: str) -> bool:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _lock:
        if _stats["day"] != today:
            _stats.update(day=today, traced_today=0, sampled_out=0, capped=0)
        if mode_requested != "real":  # real mode is rare (quota) and always worth a trace
            if random.random() >= _settings["sample_mock"]:
                _stats["sampled_out"] += 1
                return False
            if _stats["traced_today"] >= _settings["daily_limit"]:
                _stats["capped"] += 1
                return False
        _stats["traced_today"] += 1
        return True


def session_tag(session_id: str) -> str:
    return hmac.new(_SESSION_KEY, session_id.encode(), hashlib.sha256).hexdigest()[:16]


# --- the request trace ----------------------------------------------------------------------
class RequestTrace:
    """Handle on the root span; `finish()` records the outcome."""

    def __init__(self, span=None):
        self.span = span

    @property
    def traced(self) -> bool:
        return self.span is not None

    def finish(self, *, result, mode: str, mode_requested: str, note: str | None, latency_ms: float) -> None:
        if self.span is None:
            return
        response = result.response
        meta = {
            "mode": mode, "mode_requested": mode_requested, "fallback_to_mock": mode_requested == "real" and mode == "mock",
            "status": result.status, "refused": result.status == "refused_ungrounded",
            "injection_detected": result.status == "blocked_injection",
            "escalated": bool(response and response.escalate), "intent": response.intent if response else None,
            "tokens": result.tokens_used, "latency_ms": round(latency_ms, 1),
            "model": _settings.get("model") if mode == "real" else "mock",
            "actual_cost_usd": 0,  # Groq free tier; the estimate at paid rates is on the generations
        }
        for k, v in meta.items():
            if v is not None:
                self.span.set_attribute(f"langfuse.trace.metadata.{k}", v)
        self.span.set_attribute("langfuse.trace.tags", [f"mode:{mode}", f"status:{result.status}"]
                                + (["fallback"] if meta["fallback_to_mock"] else []))
        self.span.set_attribute("langfuse.observation.output", json.dumps({"status": result.status}))
        if note:
            self.span.set_attribute("langfuse.observation.status_message", note)


@contextmanager
def request_trace(trace_id: str, *, name: str, query_masked: str, session_id: str,
                  mode_requested: str, model: str) -> Iterator[RequestTrace]:
    if _tracer is None or not _sample(mode_requested):
        yield RequestTrace()
        return
    _settings["model"] = model
    token = _next_trace_id.set(int(trace_id, 16))
    try:
        cm = _span(name, None, {"langfuse.trace.name": name,
                                "langfuse.session.id": session_tag(session_id),
                                "langfuse.observation.input": json.dumps({"query": trace_text(query_masked)})},
                   root=True)
        span = cm.__enter__()  # the root span takes the request's trace_id (RequestIds)
    finally:
        _next_trace_id.reset(token)
    try:
        yield RequestTrace(span)
    except BaseException as exc:
        cm.__exit__(type(exc), exc, exc.__traceback__)
        raise
    cm.__exit__(None, None, None)


@contextmanager
def _span(name: str, kind: str | None, attrs: dict | None = None, root: bool = False) -> Iterator[Any]:
    """A span under this module's current span (or a new trace when root=True)."""
    from opentelemetry import context as otel_context
    from opentelemetry import trace
    from opentelemetry.trace import Status, StatusCode

    parent = None if root else _current.get()
    ctx = otel_context.Context() if parent is None else trace.set_span_in_context(parent)
    span = _tracer.start_span(name, context=ctx, attributes=_common(
        {**({"langfuse.observation.type": kind} if kind else {}), **(attrs or {})}))
    token = _current.set(span)
    try:
        yield span
    except BaseException as exc:
        span.set_attribute("langfuse.observation.level", "ERROR")
        span.set_attribute("langfuse.observation.status_message", type(exc).__name__)
        span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
        raise
    finally:
        _current.reset(token)
        span.end()


def _common(attrs: dict) -> dict:
    return {"langfuse.environment": _settings["environment"], "langfuse.release": _settings["release"], **attrs}


# --- stage spans ----------------------------------------------------------------------------
def _active() -> bool:
    return _tracer is not None and _current.get() is not None


def _attrs_safe(fn: Callable, *args) -> dict:
    try:
        return fn(*args) or {}
    except Exception:  # a broken attribute must never break an answer
        return {}


def _record(span, after: Callable | None, result) -> None:
    if after is not None:
        for k, v in _attrs_safe(after, result).items():
            if v is not None:
                span.set_attribute(k if k.startswith(("langfuse.", "gen_ai.")) else f"langfuse.observation.metadata.{k}", v)


def _wrap(owner: Any, attr: str, name: str | Callable, kind: str, after: Callable | None = None) -> None:
    """Replace owner.attr with a version that runs inside a span when a request is traced.
    `name` may be a function of the call's arguments; `after(result)` gives span attributes."""
    original = getattr(owner, attr)
    if getattr(original, "_traced", False):
        return

    def span_name(args, kwargs) -> str:
        return name(*args, **kwargs) if callable(name) else name

    if inspect.iscoroutinefunction(original):
        @functools.wraps(original)
        async def wrapper(*args, **kwargs):
            if not _active():
                return await original(*args, **kwargs)
            with _span(span_name(args, kwargs), kind) as span:
                result = await original(*args, **kwargs)
                _record(span, after, result)
                return result
    else:
        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            if not _active():
                return original(*args, **kwargs)
            with _span(span_name(args, kwargs), kind) as span:
                result = original(*args, **kwargs)
                _record(span, after, result)
                return result
    wrapper._traced = True
    setattr(owner, attr, wrapper)


def _usage(model: str, input_tokens: int, output_tokens: int, priced: bool) -> dict:
    out = {"langfuse.observation.model.name": model,
           "langfuse.observation.usage_details": json.dumps(
               {"input": input_tokens, "output": output_tokens, "total": input_tokens + output_tokens})}
    price = GROQ_PRICE_USD_PER_M.get(model) if priced else None
    costs = {"input": input_tokens * price["input"] / 1e6, "output": output_tokens * price["output"] / 1e6} \
        if price else {"input": 0.0, "output": 0.0}
    out["langfuse.observation.cost_details"] = json.dumps({**costs, "total": sum(costs.values())})
    return out


def instrument() -> None:
    """Wrap every pipeline stage. Idempotent; a no-op wrapper outside traced requests."""
    import crewai
    import memory
    import pipeline
    import rag.generate
    from llm.mock_llm import MockLLM
    import tools.crew_tools
    from review.mock_client import RuleBasedChatClient
    from tools.crew_tools import OrderStatusTool, RagLookupTool

    # Input guardrails and the token budget (pipeline.handle looks these names up at call time).
    _wrap(pipeline, "mask_pii", "pii_masking", "guardrail",
          lambda r: {"pii_found": sum(r.findings.values()), "pii_types": ",".join(sorted(r.findings)) or None})
    _wrap(pipeline, "detect_injection", "injection_detection", "guardrail",
          lambda r: {"injection": r.is_injection, "patterns_matched": len(r.matched)})
    _wrap(pipeline, "check_budget", "token_budget", "guardrail",
          lambda r: {"allowed": r.allowed, "estimated_tokens": getattr(r, "estimated_tokens", None)})
    # Conversation memory: resolving "it"/"that order" against the session history.
    _wrap(memory, "resolve_query", "memory", "chain", lambda r: {"resolved_chars": len(r)})
    # CrewAI: the crew, each agent, each tool.
    _wrap(pipeline, "run_crew", "crewai", "chain",
          lambda r: {"llm_calls": r.llm_calls, "tokens": r.tokens_used, "intent": r.response.intent,
                     "escalate": r.response.escalate})
    _wrap(crewai.Agent, "execute_task", lambda self, *a, **k: f"agent: {self.role}", "agent")
    _wrap(RagLookupTool, "_run", "tool: rag_lookup", "tool")
    _wrap(OrderStatusTool, "_run", "tool: check_order_status", "tool",
          lambda r: {"found": json.loads(r).get("found")})

    # Retrieval, with the answer cache. A cache hit never reaches _answer_uncached. The
    # rag_lookup tool imported `answer` by name, so its reference is replaced as well.
    def retrieval(*args, **kwargs):
        if not _active():
            return original_answer(*args, **kwargs)
        flag = _uncached.set([])
        try:
            with _span("retrieval", "retriever") as span:
                result = original_answer(*args, **kwargs)
                _record(span, lambda r: {"cache_hit": not _uncached.get(), "top_similarity": round(r.top_similarity, 4),
                                         "grounded": r.grounded, "sources": len(r.sources)}, result)
                return result
        finally:
            _uncached.reset(flag)

    def uncached(*args, **kwargs):
        if (seen := _uncached.get()) is not None:
            seen.append(1)
        return original_uncached(*args, **kwargs)

    if not getattr(rag.generate.answer, "_traced", False):
        original_answer, original_uncached = rag.generate.answer, rag.generate._answer_uncached
        retrieval._traced = uncached._traced = True
        rag.generate.answer = tools.crew_tools.answer = retrieval
        rag.generate._answer_uncached = uncached
    _wrap(rag.generate, "search", "vector_search", "retriever", lambda r: {"hits": len(r)})

    # Output side: the Autogen review and the groundedness check.
    _wrap(pipeline, "review_run", "autogen_review", "agent",
          lambda r: {"approved": r.verdict.approved, "tokens": r.tokens_used})
    _wrap(pipeline, "verify_draft", "groundedness_check", "evaluator",
          lambda r: {"passed": r.passed, "reason": (r.reason or "")[:200] or None})

    # Every LLM call. Mock models: deterministic token estimates, $0.
    original_mock_call = MockLLM.call
    if not getattr(original_mock_call, "_traced", False):
        def mock_call(self, messages, *args, **kwargs):
            if not _active():
                return original_mock_call(self, messages, *args, **kwargs)
            before_in, before_out = self._prompt_tokens, self._completion_tokens
            with _span(f"llm: {self.model}", "generation") as span:
                text = original_mock_call(self, messages, *args, **kwargs)
                _record(span, lambda _: _usage(self.model, self._prompt_tokens - before_in,
                                               self._completion_tokens - before_out, priced=False), text)
                return text
        mock_call._traced = True
        MockLLM.call = mock_call

    _wrap(RuleBasedChatClient, "create", lambda self, *a, **k: f"llm: mock-{self._name}", "generation",
          lambda r: _usage("mock-autogen", r.usage.prompt_tokens, r.usage.completion_tokens, priced=False))

    # Real models: every request the openai package sends (CrewAI, Autogen and the RAG
    # generator all use it), whatever the call path (chat.completions, responses, parse).
    from openai._base_client import AsyncAPIClient, SyncAPIClient

    def llm_name(self, cast_to, options, *a, **k) -> str:
        return f"llm: {(getattr(options, 'json_data', None) or {}).get('model', 'unknown')}"

    def llm_after(result) -> dict:
        obj = result
        if not hasattr(result, "usage") and callable(getattr(result, "parse", None)) \
                and not inspect.iscoroutinefunction(result.parse):  # with_raw_response: parse() is cached
            obj = result.parse()
        usage = getattr(obj, "usage", None)
        if usage is None:
            return {}
        model = getattr(obj, "model", None) or _settings.get("model", "unknown")
        model = model if model in GROQ_PRICE_USD_PER_M else _settings.get("model", model)
        tin = getattr(usage, "prompt_tokens", None) or getattr(usage, "input_tokens", 0) or 0
        tout = getattr(usage, "completion_tokens", None) or getattr(usage, "output_tokens", 0) or 0
        return _usage(model, int(tin), int(tout), priced=True)

    _wrap(SyncAPIClient, "request", llm_name, "generation", llm_after)
    _wrap(AsyncAPIClient, "request", llm_name, "generation", llm_after)


def disable() -> None:
    """Stop tracing (tests). The stage wrappers stay but call straight through."""
    global _tracer, _provider
    if _provider is not None:
        _provider.shutdown()
    _tracer = _provider = None


def flush(timeout_s: float = 5.0) -> None:
    if _provider is not None:
        _provider.force_flush(int(timeout_s * 1000))
