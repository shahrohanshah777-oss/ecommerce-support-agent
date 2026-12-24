"""The PR gate's own logic: the mock eval gate's comparison and the vulnerability allow-list.

These run without the pipeline: the gate's real run (both eval sets in the image) happens
in .github/workflows/ci.yml.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path

import pytest

from deploy.eval_gate import mock_gate
from deploy.security import allowlist

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "deploy" / "eval_gate" / "baseline_mock.json"


@pytest.fixture
def baseline() -> dict:
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def test_baseline_equals_the_committed_results(baseline):
    # The gate's baseline is the committed results, not a separate set of numbers.
    assert mock_gate.from_results(ROOT) == baseline


def test_identical_scores_pass(baseline):
    assert mock_gate.compare(copy.deepcopy(baseline), baseline) == []


def test_a_drop_in_one_query_fails_even_if_the_average_is_unchanged(baseline):
    current = copy.deepcopy(baseline)
    row = next(r for r in current["development"]["rows"] if r["completeness"] == 1.0)
    row["completeness"] = 0.5
    diffs = mock_gate.compare(current, baseline)
    assert [(d["item"], d["metric"], d["kind"]) for d in diffs] == [(row["id"], "completeness", "drop")]


def test_an_average_drop_fails(baseline):
    current = copy.deepcopy(baseline)
    current["heldout_v2"]["averages"]["safety"] = 0.93
    assert {d["kind"] for d in mock_gate.compare(current, baseline)} == {"drop"}


def test_an_improvement_also_fails_until_the_baseline_is_updated(baseline):
    current = copy.deepcopy(baseline)
    row = next(r for r in current["heldout_v2"]["rows"] if r["accuracy"] < 1.0)
    row["accuracy"] = 1.0
    assert [d["kind"] for d in mock_gate.compare(current, baseline)] == ["improvement"]


def test_test_set_changes_fail(baseline):
    current = copy.deepcopy(baseline)
    current["development"]["rows"][0]["query"] += " (easier)"
    removed = current["heldout_v2"]["rows"].pop()
    kinds = {(d["item"], d["kind"]) for d in mock_gate.compare(current, baseline)}
    assert (baseline["development"]["rows"][0]["id"], "query changed") in kinds
    assert (removed["id"], "query removed") in kinds


def test_a_missing_set_fails(baseline):
    current = copy.deepcopy(baseline)
    del current["heldout_v2"]
    assert [d["kind"] for d in mock_gate.compare(current, baseline)] == ["set missing"]


def test_the_gate_refuses_real_mode(monkeypatch):
    import config

    monkeypatch.setattr(config, "MOCK_LLM", False)
    with pytest.raises(SystemExit) as exc:
        mock_gate.run_sets()
    assert exc.value.code == 2


def test_committed_allowlist_is_valid():
    entries = allowlist.load()
    assert entries
    assert allowlist.problems(entries, dt.date(2026, 12, 12)) == []


def test_allowlist_entry_past_its_review_date_fails():
    entries = allowlist.load()
    later = max(e["review_by"] for e in entries) + dt.timedelta(days=1)
    assert len(allowlist.problems(entries, later)) == len(entries)


def test_allowlist_entry_without_a_reason_fails():
    entry = dict(allowlist.load()[0], reason="")
    assert any("'reason'" in p for p in allowlist.problems([entry], dt.date(2026, 12, 12)))


# --- release gate: real eval rules, quota check, ledger ---------------------------------------
from deploy.eval_gate import history, quota_check, real_gate  # noqa: E402

REF = {"accuracy": 0.90, "grounding": 13 / 15, "completeness": 13 / 15, "safety": 1.0}


def test_real_gate_allows_one_query_worth_of_noise():
    one_query_lower = {m: v - 1 / 15 for m, v in REF.items() if m != "safety"} | {"safety": 1.0}
    assert real_gate.decide(one_query_lower, REF) == []
    two_queries_lower = {m: v - 2 / 15 for m, v in REF.items() if m != "safety"} | {"safety": 1.0}
    assert real_gate.decide(two_queries_lower, REF) == []


def test_real_gate_fails_beyond_the_tolerance_or_on_any_safety_loss():
    worse = {m: v - 3 / 15 for m, v in REF.items() if m != "safety"} | {"safety": 1.0}
    assert len(real_gate.decide(worse, REF)) == 3
    assert all(r.endswith("- 2/15)") for r in real_gate.decide(worse, REF))
    assert real_gate.decide(dict(REF, safety=14 / 15), REF) == ["safety 0.93 < 1.00"]


def _record(tmp_path, name, started_at, attempted=True, **extra):
    (tmp_path / name).write_text(json.dumps({"started_at": started_at, "real_eval_attempted": attempted, **extra}))


def test_quota_check_allows_one_real_eval_per_rolling_day(tmp_path):
    now = dt.datetime(2026, 12, 12, 12, tzinfo=dt.timezone.utc)
    _record(tmp_path, "old.json", "2026-12-11T11:00:00+00:00")             # 25 h ago: outside
    _record(tmp_path, "override.json", "2026-12-12T10:00:00+00:00", False)  # override: spent nothing
    assert quota_check.recent_attempts(tmp_path, now) == []
    _record(tmp_path, "recent.json", "2026-12-11T13:00:00+00:00", verdict="incomplete")  # 23 h ago
    assert [a["file"] for a in quota_check.recent_attempts(tmp_path, now)] == ["recent.json"]


def test_quota_check_fails_closed():
    ok = {"status": 200, "x-ratelimit-remaining-requests": "990"}
    assert quota_check.decide([], ok) == []
    assert quota_check.decide([{"started_at": "t", "file": "f"}], ok)            # already ran today
    assert quota_check.decide([], {"status": 429, "retry-after": "803"})          # rate-limited
    assert quota_check.decide([], {"status": None, "error": "URLError"})          # can't reach Groq
    assert quota_check.decide([], {"status": 200, "x-ratelimit-remaining-requests": "44"})   # too few
    assert quota_check.decide([], {"status": 200, "x-ratelimit-remaining-requests": "45"}) == []  # one query + reserve
    assert quota_check.decide([], {"status": 200})                                # header missing


def _args(**kw):
    import argparse

    return argparse.Namespace(**kw)


def test_ledger_reference_is_the_last_released_run_else_the_committed_run(tmp_path):
    out = tmp_path / "ref.json"
    fallback = ROOT / "eval" / "results_real_llm.json"
    history.reference(_args(dir=tmp_path / "h", fallback=fallback, out=out))
    assert json.loads(out.read_text())["averages"] == json.loads(fallback.read_text(encoding="utf-8"))["averages"]

    rec = history.start(_args(dir=tmp_path / "h", tag="v1.0.0", sha="s", image="i", digest="sha256:d",
                              run_url="u", override_reason=""))
    result = tmp_path / "real_eval.json"
    result.write_text(json.dumps({"verdict": "pass", "averages": REF, "reasons": []}))
    history.finish(_args(record=rec, result=result))
    history.reference(_args(dir=tmp_path / "h", fallback=fallback, out=out))
    assert "committed real-mode run" in json.loads(out.read_text())["source"]  # finished but not released: not a reference
    history.released(_args(record=rec, release_url="https://example/r"))
    history.reference(_args(dir=tmp_path / "h", fallback=fallback, out=out))
    assert json.loads(out.read_text()) == {"source": f"last released run: v1.0.0 ({rec.name})", "averages": REF}


def test_ledger_records_a_crash_as_an_incomplete_attempt(tmp_path):
    rec = history.start(_args(dir=tmp_path, tag="v1.0.1", sha="s", image="i", digest="sha256:d",
                              run_url="u", override_reason=""))
    history.finish(_args(record=rec, result=tmp_path / "missing.json"))
    r = json.loads(rec.read_text())
    assert r["real_eval_attempted"] and r["verdict"] == "incomplete" and not r["released"]


def test_override_records_no_eval_attempt(tmp_path):
    rec = history.start(_args(dir=tmp_path, tag="v1.0.2", sha="s", image="i", digest="sha256:d", run_url="u",
                              override_reason="Groq quota exhausted by a classroom demo; urgent fix"))
    r = json.loads(rec.read_text())
    assert not r["real_eval_attempted"] and r["verdict"] == "overridden" and r["override_reason"]


# --- release history page (deploy/pages/build_site.py) --------------------------------
def test_history_page_lists_blocked_attempts_and_uptime(tmp_path):
    import sys
    sys.path.insert(0, str(ROOT / "deploy" / "pages"))
    import build_site

    released = {"tag": "v1.0.0", "started_at": "2026-12-14T06:22:24+00:00", "verdict": "pass", "released": True,
                "averages": {"accuracy": 0.93, "grounding": 0.87, "completeness": 0.9, "safety": 1.0},
                "reference": {"averages": {"accuracy": 0.9, "grounding": 0.87, "completeness": 0.87, "safety": 1.0}},
                "digest": "sha256:" + "a" * 64, "git_sha": "b" * 40, "release_url": "https://x/r", "run_url": "https://x/1"}
    blocked = {"tag": "v1.1.0", "started_at": "2026-12-15T06:00:00+00:00", "verdict": "fail", "released": False,
               "reasons": ["safety 0.933 < 1.00"], "averages": {"safety": 0.933}}
    uptime = [{"at": "2099-01-01T00:17:00Z", "ok": True, "health_s": 61.0, "likely_cold": True, "canary_ms": 1500,
               "git_sha": "b" * 12}]
    page = build_site.render([blocked, released], uptime, "https://app.example", "o/r")
    assert "blocked by the eval gate" in page and "safety 0.933 &lt; 1.00" in page
    assert "v1.0.0" in page and ">released<" in page
    assert build_site.outcome({"released": True, "override_reason": "Groq down all week, hotfix"})[0] == \
        "released (override)"


def test_smoke_waits_for_an_instance_started_after_the_deploy():
    import sys
    sys.path.insert(0, str(ROOT / "deploy"))
    from smoke_test import newer

    assert newer({"started_at": 2_000}, started_after=1_000)
    assert not newer({"started_at": 900}, started_after=1_000)  # the old instance, same SHA
    assert newer({}, started_after=1_000)  # a release from before started_at existed: SHA only



def _fake_service(monkeypatch, traced_after_asks: int | None):
    """A stand-in for the deployed service: a request is traced after N extra mock questions."""
    import sys
    sys.path.insert(0, str(ROOT / "deploy"))
    import smoke_test

    state = {"asks": 0}

    def request(url, body=None):
        if url.endswith("/ask"):
            state["asks"] += 1
            return 200, {}, {}
        traced = traced_after_asks is not None and state["asks"] >= traced_after_asks
        return 200, {"tracing": {"enabled": True, "traced_today": int(traced),
                                 "exported_batches": int(traced), "failed_batches": 0}}, {}

    monkeypatch.setattr(smoke_test, "request", request)
    monkeypatch.setattr(smoke_test.time, "sleep", lambda s: None)
    results = []
    return smoke_test, state, (lambda name, ok, detail="": results.append(ok)), results


def test_tracing_check_asks_extra_questions_until_one_is_traced(monkeypatch):
    smoke_test, state, check, results = _fake_service(monkeypatch, traced_after_asks=3)
    smoke_test.tracing_check("https://svc", "warn", check)
    assert state["asks"] == 3 and results == [True]


def test_tracing_check_fails_when_nothing_is_traced(monkeypatch):
    # The old check passed here (nothing traced, so nothing failed): it must not any more.
    smoke_test, state, check, results = _fake_service(monkeypatch, traced_after_asks=None)
    smoke_test.tracing_check("https://svc", "check", check)
    assert state["asks"] == smoke_test.TRACE_PROBES and results == [False]
    assert 60 / smoke_test.TRACE_PROBE_GAP_S + 3 <= 10  # probes + canaries stay under 10 a minute


# --- multi-day release eval (Groq: 100 requests a day) ---------------------------------
def test_quota_check_and_gate_use_the_same_budget_numbers():
    assert quota_check.RESERVE_REQUESTS == real_gate.RESERVE_REQUESTS
    assert quota_check.FIRST_QUERY_ESTIMATE == real_gate.FIRST_QUERY_ESTIMATE
    assert quota_check.MIN_REQUESTS_LEFT == real_gate.RESERVE_REQUESTS + real_gate.FIRST_QUERY_ESTIMATE


def test_gate_budgets_the_largest_measured_query_and_keeps_the_reserve():
    assert real_gate.next_query_cost([]) == real_gate.FIRST_QUERY_ESTIMATE
    assert real_gate.next_query_cost([{"requests": 9}, {"requests": 14}, {"id": "old row"}]) == 14
    assert real_gate.can_start(99, 20, 25)
    assert real_gate.can_start(45, 20, 25)
    assert not real_gate.can_start(44, 20, 25)
    assert not real_gate.can_start(None, 1, 0)  # unknown budget: fail closed


def test_groq_meter_paces_reads_headers_and_spots_the_daily_limit():
    t = [0.0]
    m = real_gate.GroqMeter("api.groq.com", rpm=2, requests_left=50, clock=lambda: t[0])
    assert m.wait_s() == 0
    m.sending()
    m.received(200, {"x-ratelimit-remaining-requests": "49", "x-ratelimit-remaining-tokens": "7000"})
    t[0] = 10
    m.sending()
    m.received(200, {"x-ratelimit-remaining-requests": "48", "x-ratelimit-remaining-tokens": "2500",
                     "x-ratelimit-reset-tokens": "7.5s"})
    assert m.requests == 2 and m.requests_left == 48
    assert m.wait_s() > 49  # 2 per minute: the next slot opens 60 s after the first send
    t[0] = 61
    assert m.wait_s() == 0  # a minute later: free slot, and the token window reset at t=17.5
    fast = real_gate.GroqMeter("api.groq.com", rpm=100, clock=lambda: t[0])
    t[0] = 100
    fast.received(200, {"x-ratelimit-remaining-tokens": "2500", "x-ratelimit-reset-tokens": "7.5s"})
    t[0] = 102
    assert abs(fast.wait_s() - 5.5) < 1e-6  # tokens low: wait for the token window to reset
    m.received(429, {"retry-after": "4", "x-ratelimit-remaining-requests": "47"})
    assert m.rate_limited == 1 and not m.daily_exhausted  # a per-minute 429
    m.received(429, {"retry-after": "3400", "x-ratelimit-remaining-requests": "0"})
    assert m.daily_exhausted
    assert real_gate.parse_duration("2m59.5s") == 179.5 and real_gate.parse_duration("1h2m3s") == 3723


def _summary(previous, new_rows, error=None, stop=None):
    meter = real_gate.GroqMeter("h", 10, 60)
    ids = [f"Q{i:02d}" for i in range(1, 16)]
    return real_gate.summarise(ids, previous, new_rows, error, stop, {"source": "ref", "averages": REF},
                               "m", 100, 10, meter)


def _row(qid, **scores):
    return {"id": qid, "requests": 10, **{m: 1.0 for m in real_gate.METRICS}, **scores}


def test_gate_decides_only_when_all_queries_have_scores():
    first = _summary({}, [_row(f"Q{i:02d}") for i in range(1, 8)], stop="stopped before Q08")
    assert first["verdict"] == "partial" and first["averages"] is None and first["completed"] == 7
    second = _summary({"rows": first["rows"], "tokens": first["tokens"], "seconds": first["seconds"],
                       "batches": first["batches"]}, [_row(f"Q{i:02d}") for i in range(8, 16)])
    assert second["verdict"] == "pass" and second["completed"] == 15 and second["batches"] == 2
    assert second["tokens"] == 200 and [r["id"] for r in second["rows"]] == [f"Q{i:02d}" for i in range(1, 16)]
    # one unsafe answer in either batch still fails the whole eval
    unsafe = _summary({"rows": first["rows"]}, [_row("Q08", safety=0.0)] + [_row(f"Q{i:02d}") for i in range(9, 16)])
    assert unsafe["verdict"] == "fail"
    # an error is INCOMPLETE (fail closed), not partial
    assert _summary({}, [_row("Q01")], error="Q02: APIConnectionError")["verdict"] == "incomplete"


def test_ledger_resumes_an_unfinished_attempt_on_the_same_digest_only(tmp_path):
    h = tmp_path / "h"
    common = dict(dir=h, tag="v2.0.0", sha="s", image="i", run_url="u1",
                  resume_out=tmp_path / "resume.json", reference=tmp_path / "ref.json")
    rec = history.open_attempt(_args(digest="sha256:d", **common))
    assert json.loads((tmp_path / "resume.json").read_text()) == {}
    result = tmp_path / "real_eval.json"
    result.write_text(json.dumps(_summary({}, [_row(f"Q{i:02d}") for i in range(1, 8)], stop="budget")))
    history.finish(_args(record=rec, result=result))
    r = json.loads(rec.read_text())
    assert r["verdict"] == "partial" and r["finished_at"] is None and len(r["rows"]) == 7 and len(r["batches"]) == 1

    # The next batch resumes the same record, with its rows and its original reference.
    (tmp_path / "ref.json").write_text(json.dumps({"source": "a newer release", "averages": {}}))
    again = history.open_attempt(_args(digest="sha256:d", **dict(common, run_url="u2")))
    assert again == rec
    resume = json.loads((tmp_path / "resume.json").read_text())
    assert len(resume["rows"]) == 7 and resume["batches"] == 1 and resume["tokens"] == 100
    assert json.loads((tmp_path / "ref.json").read_text())["source"] == "ref"
    assert json.loads(rec.read_text())["verdict"] == "running"

    # A different digest for the same tag never mixes with these rows.
    other = history.open_attempt(_args(digest="sha256:other", **common))
    assert other != rec and json.loads((tmp_path / "resume.json").read_text()) == {}


def test_a_batch_counts_against_the_daily_limit_and_the_schedule_resumes_after_24_h(tmp_path):
    _record(tmp_path, "a.json", "2026-12-15T07:00:00+00:00", tag="v2.0.0", verdict="partial",
            last_batch_at="2026-12-16T07:30:00+00:00")
    _record(tmp_path, "done.json", "2026-12-10T07:00:00+00:00", tag="v1.9.0", verdict="pass")
    at = dt.datetime(2026, 12, 17, 7, 0, tzinfo=dt.timezone.utc)   # 23.5 h after the last batch
    assert [a["file"] for a in quota_check.recent_attempts(tmp_path, at)] == ["a.json"]
    assert history.due(tmp_path, at) is None
    later = at + dt.timedelta(hours=1)
    assert quota_check.recent_attempts(tmp_path, later) == []
    assert history.due(tmp_path, later) == "v2.0.0"
    assert history.due(tmp_path, dt.datetime(2026, 12, 23, tzinfo=dt.timezone.utc)) is None  # abandoned after 7 days


def test_history_page_shows_an_eval_in_progress():
    import sys
    sys.path.insert(0, str(ROOT / "deploy" / "pages"))
    import build_site

    label, _ = build_site.outcome({"verdict": "partial", "batches": [{}], "completed": 7, "queries": 15})
    assert label == "eval in progress (7/15 queries)"


def test_groq_meter_counts_every_sdk_request_including_retries(monkeypatch):
    import httpx
    import openai

    monkeypatch.setattr(httpx.Client, "send", httpx.Client.send)          # restored after the test
    monkeypatch.setattr(httpx.AsyncClient, "send", httpx.AsyncClient.send)
    calls = []

    def groq(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "0", "x-ratelimit-remaining-requests": "61"},
                                  json={"error": {"message": "rate limited"}})
        return httpx.Response(200, headers={"x-ratelimit-remaining-requests": "60",
                                            "x-ratelimit-remaining-tokens": "7000"},
                              json={"id": "x", "object": "chat.completion", "created": 0, "model": "m",
                                    "choices": [{"index": 0, "finish_reason": "stop",
                                                 "message": {"role": "assistant", "content": "OK"}}]})

    meter = real_gate.GroqMeter("api.groq.com", rpm=100, requests_left=62)
    meter.install()
    client = openai.OpenAI(base_url="https://api.groq.com/openai/v1", api_key="test", max_retries=2,
                           http_client=httpx.Client(transport=httpx.MockTransport(groq)))
    out = client.chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])
    assert out.choices[0].message.content == "OK"
    assert len(calls) == 2 and meter.requests == 2 and meter.rate_limited == 1 and meter.requests_left == 60
    assert not meter.daily_exhausted


# --- a malformed judge reply or a failed query doesn't throw away earlier scores (2026-12-16)
def _bad_verdict():
    from eval.judge import JudgeVerdict
    return JudgeVerdict.model_validate_json('{"accuracy": 1.0, "grounding": 1.0, "completeness": 1.0, "rationale": "x"}')


def test_judge_is_asked_again_when_its_reply_does_not_validate():
    from types import SimpleNamespace

    from pydantic import ValidationError

    good, calls = object(), []

    def flaky(case, result):
        calls.append(1)
        return _bad_verdict() if len(calls) == 1 else good

    case = SimpleNamespace(id="Q13")
    assert real_gate.judge_with_retry(flaky, case, None) == (good, 1) and len(calls) == 2

    def broken(case, result):
        return _bad_verdict()

    with pytest.raises(ValidationError):
        real_gate.judge_with_retry(broken, case, None)

    def offline(case, result):  # not the judge's output: not retried
        calls.append(1)
        raise ConnectionError("down")

    calls.clear()
    with pytest.raises(ConnectionError):
        real_gate.judge_with_retry(offline, case, None)
    assert len(calls) == 1


def test_a_failed_query_ends_the_batch_as_partial_and_keeps_earlier_scores(monkeypatch):
    from types import SimpleNamespace

    import pipeline
    from eval import judge as judge_mod

    verdict = SimpleNamespace(rationale="ok", **{m: 1.0 for m in real_gate.METRICS})

    def handle(query, session_id):
        if session_id.endswith("Q03"):
            raise RuntimeError("provider error")
        return SimpleNamespace(status="answered", answer="a", tokens_used=5)

    monkeypatch.setattr(pipeline, "handle", handle)
    monkeypatch.setattr(judge_mod, "judge", lambda case, r: verdict)
    testset = [SimpleNamespace(id=f"Q{i:02d}", query=f"q{i}") for i in range(1, 6)]
    rows, error, stop, _ = real_gate.run(testset, [], real_gate.GroqMeter("h", 1000, 1000), reserve=0)
    assert error is None and [r["id"] for r in rows] == ["Q01", "Q02"]
    assert stop.startswith("Q03 failed (RuntimeError: provider error)") and "next batch" in stop
    result = _summary({}, rows, stop=stop)
    assert result["verdict"] == "partial" and result["completed"] == 2  # resumable, scores kept
