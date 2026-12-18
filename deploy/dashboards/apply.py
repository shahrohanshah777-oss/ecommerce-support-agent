"""Langfuse dashboards as code: build the production dashboard from production.json.

Run by .github/workflows/dashboards.yml (manual). Three steps:

1. **check** (offline, also in the test suite): every widget uses a view, measure,
   aggregation, chart type and grid position that Langfuse's API accepts.
2. **verify**: runs each widget's query once through Langfuse's Metrics API over the last
   7 days and prints the result, so a filter that matches nothing is visible before the
   dashboard is built. (The Hobby plan allows 100 Metrics API calls a day; this uses one
   per widget.)
3. **apply**: deletes the dashboard of the same name and its widgets, if it exists, then
   creates the widgets and the dashboard and places them. The file is the source of truth:
   edits made in the UI are overwritten on the next run.

API: Langfuse's dashboard endpoints are under /api/public/unstable (cloud.langfuse.com/
generated/api/openapi.yml, checked 2026-12-18): they may change, which is why this runs
by hand and not on every merge. Only classic single-query widgets can be made through the
API; multi-query widgets and formulas (for example tokens per request) are UI-only, so the
dashboard shows totals and counts instead.

Auth: a Langfuse secret key and project ID from the environment (LANGFUSE_SECRET_KEY,
LANGFUSE_PROJECT_ID). Langfuse documents two forms, a Bearer secret key with a
langfuse-project-id header, and Basic auth; the first that works is used. The key is
never printed.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HOST = "https://cloud.langfuse.com"  # EU region, as the app's tracing endpoint
SPEC = Path(__file__).with_name("production.json")

# From the OpenAPI spec (checked 2026-12-18).
CHART_TYPES = {"LINE_TIME_SERIES", "AREA_TIME_SERIES", "BAR_TIME_SERIES", "HORIZONTAL_BAR", "VERTICAL_BAR",
               "PIE", "NUMBER", "HISTOGRAM", "PIVOT_TABLE"}
AGGREGATIONS = {"sum", "avg", "count", "max", "min", "p50", "p75", "p90", "p95", "p99", "histogram"}
OBSERVATION_MEASURES = {"count", "latency", "streamingLatency", "inputTokens", "outputTokens", "totalTokens",
                        "inputTokensPerSecond", "outputTokensPerSecond", "tokensPerSecond", "inputCost",
                        "outputCost", "totalCost", "timeToFirstToken", "countScores"}
OBSERVATION_DIMENSIONS = {"environment", "type", "name", "level", "version", "tags", "release", "traceName",
                          "traceRelease", "traceVersion", "providedModelName", "promptName", "promptVersion",
                          "isRootObservation", "startTimeMonth"}
GRID_COLUMNS = 12
WIDGET_KEYS = {"name", "chartType", "metrics", "dimensions", "place", "root", "tags", "type", "level",
               "name_is", "metadata"}


# --- the spec -> API requests ----------------------------------------------------------
def filters(w: dict, environment: str) -> list[dict]:
    f = [{"column": "environment", "operator": "=", "value": environment, "type": "string"}]
    if w.get("root"):
        f.append({"column": "isRootObservation", "operator": "=", "value": True, "type": "boolean"})
    if w.get("tags"):
        f.append({"column": "tags", "operator": "any of", "value": w["tags"], "type": "arrayOptions"})
    for column, key in (("type", "type"), ("level", "level"), ("name", "name_is")):
        if w.get(key):
            f.append({"column": column, "operator": "=", "value": w[key], "type": "string"})
    for k, v in (w.get("metadata") or {}).items():
        f.append({"column": "metadata", "key": k, "operator": "=", "value": v, "type": "stringObject"})
    return f


def widget_request(w: dict, environment: str) -> dict:
    return {"name": w["name"], "description": "", "view": "observations",
            "dimensions": [{"field": d} for d in w.get("dimensions", [])],
            "metrics": [{"measure": m, "agg": a} for m, a in w["metrics"]],
            "filters": filters(w, environment), "chartType": w["chartType"]}


def metrics_query(w: dict, environment: str, now: datetime) -> dict:
    return {"view": "observations",
            "dimensions": [{"field": d} for d in w.get("dimensions", [])],
            "metrics": [{"measure": m, "aggregation": a} for m, a in w["metrics"]],
            "filters": filters(w, environment),
            "fromTimestamp": (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "toTimestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ")}


def check(spec: dict) -> list[str]:
    problems, cells = [], {}
    if not spec.get("name") or not spec.get("environment"):
        problems.append("the dashboard needs a name and an environment")
    for w in spec.get("widgets", []):
        n = w.get("name", "?")
        if set(w) - WIDGET_KEYS:
            problems.append(f"{n}: unknown keys {sorted(set(w) - WIDGET_KEYS)}")
        if w.get("chartType") not in CHART_TYPES:
            problems.append(f"{n}: chart type {w.get('chartType')!r}")
        for m, a in w.get("metrics") or [["", ""]]:
            if m not in OBSERVATION_MEASURES or a not in AGGREGATIONS:
                problems.append(f"{n}: metric {m!r} / {a!r}")
        for d in w.get("dimensions", []):
            if d not in OBSERVATION_DIMENSIONS:
                problems.append(f"{n}: dimension {d!r}")
        x, y, width, height = w.get("place", (0, 0, 0, 0))
        if width < 1 or height < 1 or x < 0 or y < 0 or x + width > GRID_COLUMNS:
            problems.append(f"{n}: place {w.get('place')} is outside the {GRID_COLUMNS}-column grid")
        mine = {(cx, cy) for cx in range(x, x + width) for cy in range(y, y + height)}
        for other in sorted({cells[c] for c in mine if c in cells}):
            problems.append(f"{n}: overlaps {other}")
        cells.update({c: n for c in mine})
    if len({w.get("name") for w in spec.get("widgets", [])}) != len(spec.get("widgets", [])):
        problems.append("widget names must be unique")
    return problems


# --- the API ---------------------------------------------------------------------------
class Langfuse:
    def __init__(self, secret_key: str, project_id: str, host: str = HOST):
        self.host, self.project_id = host.rstrip("/"), project_id
        basic = base64.b64encode(f"{project_id}:{secret_key}".encode()).decode()
        self._auths = [("bearer", {"Authorization": f"Bearer {secret_key}", "langfuse-project-id": project_id}),
                       ("basic", {"Authorization": f"Basic {basic}"})]
        self.auth_name, self._headers = None, None

    def _send(self, method: str, path: str, headers: dict, body=None, query=None):
        url = self.host + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method,
                                     headers={**headers, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                text = r.read().decode() or "{}"
                return r.status, json.loads(text)
        except urllib.error.HTTPError as e:
            return e.code, {"error": e.read().decode(errors="replace")[:500]}

    def call(self, method: str, path: str, body=None, query=None):
        if self._headers is None:  # pick the auth form that works, once
            for name, headers in self._auths:
                status, out = self._send("GET", "/api/public/unstable/dashboards", headers)
                if status not in (401, 403):
                    self.auth_name, self._headers = name, headers
                    print(f"Langfuse auth: {name} (HTTP {status})", flush=True)
                    break
            else:
                raise SystemExit(f"Langfuse refused both auth forms (HTTP {status}): check LANGFUSE_SECRET_KEY "
                                 "and LANGFUSE_PROJECT_ID")
        status, out = self._send(method, path, self._headers, body, query)
        if status >= 400:
            raise SystemExit(f"{method} {path}: HTTP {status}: {out.get('error', out)}")
        return out


def items(out) -> list:
    return out if isinstance(out, list) else out.get("data", [])


def verify(lf: Langfuse, spec: dict) -> None:
    now = datetime.now(timezone.utc)
    for w in spec["widgets"]:
        q = metrics_query(w, spec["environment"], now)
        out = lf.call("GET", "/api/public/v2/metrics", query={"query": json.dumps(q)})
        rows = items(out)
        print(f"  {w['name']}: {json.dumps(rows[:6])}", flush=True)


def apply(lf: Langfuse, spec: dict) -> str:
    for d in items(lf.call("GET", "/api/public/unstable/dashboards")):
        if d.get("name") == spec["name"]:
            full = lf.call("GET", f"/api/public/unstable/dashboards/{d['id']}")
            old = [p.get("widgetId") for p in (full.get("definition") or {}).get("widgets", []) if p.get("widgetId")]
            lf.call("DELETE", f"/api/public/unstable/dashboards/{d['id']}")
            for wid in old:
                lf.call("DELETE", f"/api/public/unstable/dashboard-widgets/{wid}")
            print(f"Deleted the previous dashboard and its {len(old)} widgets", flush=True)
    dash = lf.call("POST", "/api/public/unstable/dashboards",
                   {"name": spec["name"], "description": spec.get("description", "")})
    for w in spec["widgets"]:
        made = lf.call("POST", "/api/public/unstable/dashboard-widgets", widget_request(w, spec["environment"]))
        x, y, width, height = w["place"]
        lf.call("POST", f"/api/public/unstable/dashboards/{dash['id']}/placements",
                {"type": "widget", "widgetId": made["id"], "x": x, "y": y, "width": width, "height": height})
        print(f"  added {w['name']}", flush=True)
    return dash["id"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("check", "verify", "apply"))
    ap.add_argument("--spec", default=str(SPEC))
    args = ap.parse_args()
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    problems = check(spec)
    for p in problems:
        print(f"PROBLEM  {p}")
    if problems or args.step == "check":
        print(f"Spec check: {'FAIL' if problems else 'PASS'} ({len(spec.get('widgets', []))} widgets)")
        return 1 if problems else 0
    key, project = os.environ.get("LANGFUSE_SECRET_KEY"), os.environ.get("LANGFUSE_PROJECT_ID")
    if not key or not project:
        print("LANGFUSE_SECRET_KEY and LANGFUSE_PROJECT_ID must be set")
        return 1
    lf = Langfuse(key, project)
    if args.step == "verify":
        print("Each widget's query over the last 7 days:")
        verify(lf, spec)
        return 0
    dash_id = apply(lf, spec)
    print(f"Dashboard ready: {HOST}/project/{project}/dashboards/{dash_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
