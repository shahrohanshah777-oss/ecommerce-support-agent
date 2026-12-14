"""Phase 4: one uptime check of production, run hourly by .github/workflows/uptime.yml.

1. GET /health, timed from the first try. Render's free service sleeps after 15 idle
   minutes and the next request waits while it starts, so this time is the cold start
   whenever the service was asleep (it is recorded either way; see `likely_cold`).
2. GET /ready (index and embedding model loaded) and /version (which release is live).
3. One mock canary question with a known answer (Q01, the same check as the smoke tests).

Prints one JSON line (appended to the uptime log on the `uptime-log` branch) and exits
1 if production is down or answers wrongly. Standard library only.

    python deploy/uptime_check.py --url https://... [--out result.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import CANARIES, request  # noqa: E402

CANARY = CANARIES[0]  # retrieval: "How many days do I get to return a home decor item?"
COLD_START_S = 10.0  # a warm /health answers in well under a second


def check(base: str, budget_s: float = 180) -> dict:
    out: dict = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": False}
    t0 = time.monotonic()
    status, error = None, None
    while time.monotonic() - t0 < budget_s:  # a waking service may drop the first connection
        try:
            status, _, _ = request(f"{base}/health", timeout=120)
            if status == 200:
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            error = type(exc).__name__
        time.sleep(5)
    out["health_s"] = round(time.monotonic() - t0, 2)
    out["likely_cold"] = out["health_s"] >= COLD_START_S
    if status != 200:
        out["problem"] = f"/health {status or error}"
        return out

    status, ready, _ = request(f"{base}/ready", timeout=120)
    out["ready_s"] = round(time.monotonic() - t0, 2)
    _, version, _ = request(f"{base}/version", timeout=60)
    out["git_sha"] = (version.get("git_sha") or "")[:12]
    if status != 200:
        out["problem"] = f"/ready {status}: {ready.get('checks')}"
        return out

    t = time.perf_counter()
    status, body, _ = request(f"{base}/ask", {"query": CANARY["query"], "session_id": "uptime"}, timeout=120)
    out["canary_ms"] = round((time.perf_counter() - t) * 1000)
    answer = body.get("answer", "")
    if status != 200 or body.get("status") != CANARY["status"] or not all(s in answer for s in CANARY["contains"]):
        out["problem"] = f"canary: HTTP {status}, status {body.get('status')!r}"
        return out
    out["ok"] = True
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--out")
    args = ap.parse_args()
    result = check(args.url.rstrip("/"))
    line = json.dumps(result, sort_keys=True)
    print(line)
    if args.out:
        Path(args.out).write_text(line + "\n", encoding="utf-8")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
