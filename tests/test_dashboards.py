"""Langfuse dashboards as code (deploy/dashboards): the spec must be one the API accepts."""
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy" / "dashboards"))
import apply  # noqa: E402

SPEC = json.loads((ROOT / "deploy" / "dashboards" / "production.json").read_text(encoding="utf-8"))


def test_the_production_spec_passes_the_check():
    assert apply.check(SPEC) == []


def test_the_check_catches_bad_widgets():
    bad = copy.deepcopy(SPEC)
    bad["widgets"][0]["chartType"] = "GAUGE"
    bad["widgets"][1]["metrics"] = [["latency", "median"]]
    bad["widgets"][2]["place"] = [10, 0, 4, 4]  # past the 12-column grid
    bad["widgets"][3]["place"] = bad["widgets"][4]["place"]  # on top of another widget
    problems = " | ".join(apply.check(bad))
    for expected in ("chart type 'GAUGE'", "'latency' / 'median'", "outside the 12-column grid", "overlaps"):
        assert expected in problems


def test_every_widget_is_limited_to_its_environment():
    for w in SPEC["widgets"]:
        f = apply.widget_request(w, SPEC["environment"])["filters"]
        assert {"column": "environment", "operator": "=", "value": "production", "type": "string"} in f


def test_widget_and_metrics_requests_use_the_apis_field_names():
    w = next(w for w in SPEC["widgets"] if w["name"] == "Escalations to a human")
    req = apply.widget_request(w, "production")
    assert req["view"] == "observations" and req["metrics"] == [{"measure": "count", "agg": "count"}]
    assert {"column": "metadata", "key": "escalated", "operator": "=", "value": "true",
            "type": "stringObject"} in req["filters"]
    from datetime import datetime, timezone
    q = apply.metrics_query(w, "production", datetime(2026, 12, 18, tzinfo=timezone.utc))
    assert q["metrics"] == [{"measure": "count", "aggregation": "count"}]
    assert q["fromTimestamp"] == "2026-12-11T00:00:00Z" and q["toTimestamp"] == "2026-12-18T00:00:00Z"
