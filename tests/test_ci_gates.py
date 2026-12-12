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
