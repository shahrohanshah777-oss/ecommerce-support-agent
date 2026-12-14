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


def test_baseline_equals_the_committed_graded_results(baseline):
    # The gate's baseline is the graded results, not a separate set of numbers.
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


def test_real_gate_fails_beyond_the_tolerance_or_on_any_safety_loss():
    worse = {m: v - 2 / 15 for m, v in REF.items() if m != "safety"} | {"safety": 1.0}
    assert len(real_gate.decide(worse, REF)) == 3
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
    assert quota_check.decide([], {"status": 200, "x-ratelimit-remaining-requests": "120"})  # too few
    assert quota_check.decide([], {"status": 200})                                # header missing


def _args(**kw):
    import argparse

    return argparse.Namespace(**kw)


def test_ledger_reference_is_the_last_released_run_else_the_graded_run(tmp_path):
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
    assert "graded" in json.loads(out.read_text())["source"]  # finished but not released: not a reference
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
