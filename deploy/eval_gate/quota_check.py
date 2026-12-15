"""Can a batch of the real-LLM release eval run now? Fail closed if in doubt.

Groq limits gpt-oss-120b per organisation over a rolling window: 200,000 tokens and (as
checked on 2026-12-15) 100 requests a day. One full release eval (15 queries plus the LLM
judge) used 87,475 tokens (v0.1.0) but needs more requests than one day allows, so
real_gate.py runs it in daily batches. Groq reports requests left today and tokens left
this MINUTE in its response headers, but publishes no tokens left per DAY.
The checks, all of which must pass:

  1. Ledger: no eval batch started in the last 24 hours (records on the eval-history
     branch, deploy/eval_gate/history/*.json; batches that failed count too, because they
     spent requests). At most one batch a day.
  2. Probe: one tiny request to Groq (a few tokens) succeeds, so the organisation isn't
     already rate-limited, and at least MIN_REQUESTS_LEFT requests remain today: one
     query's estimate plus the reserve kept for the live demo (real_gate.py's numbers).

If today's requests run out mid-batch anyway (the live demo uses the same organisation),
real_gate.py discards the interrupted query and ends the batch as partial; the release
is never approved on partial results.

    GROQ_API_KEY=... python deploy/eval_gate/quota_check.py --history DIR [--out FILE]

Exit code 0 = go, 1 = no-go (reasons printed). Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.groq.com/openai/v1")
MODEL = os.environ.get("LLM_MODEL", "openai/gpt-oss-120b")
# Same numbers as real_gate.RESERVE_REQUESTS and FIRST_QUERY_ESTIMATE (a test checks).
RESERVE_REQUESTS = 25
FIRST_QUERY_ESTIMATE = 20
MIN_REQUESTS_LEFT = RESERVE_REQUESTS + FIRST_QUERY_ESTIMATE
WINDOW = dt.timedelta(hours=24)


def recent_attempts(history: Path, now: dt.datetime) -> list[dict]:
    """Ledger entries whose latest eval batch started within the window (newest first)."""
    out = []
    for p in sorted(history.glob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
            last = rec.get("last_batch_at") or rec["started_at"]
            at = dt.datetime.fromisoformat(last)
        except (ValueError, KeyError, json.JSONDecodeError):
            continue
        if rec.get("real_eval_attempted") and now - at < WINDOW:
            out.append({"file": p.name, "started_at": last, "verdict": rec.get("verdict")})
    return sorted(out, key=lambda r: r["started_at"], reverse=True)


def probe(api_key: str) -> dict:
    """One minimal chat completion; returns status and the rate-limit headers Groq sends."""
    body = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": "Reply with OK."}],
                       "max_tokens": 16, "temperature": 0}).encode()
    req = urllib.request.Request(f"{BASE_URL}/chat/completions", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                                          "User-Agent": "release-quota-check"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            status, headers = r.status, r.headers
    except urllib.error.HTTPError as e:
        status, headers = e.code, e.headers
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {"status": None, "error": type(e).__name__}
    keep = ("x-ratelimit-limit-requests", "x-ratelimit-remaining-requests", "x-ratelimit-limit-tokens",
            "x-ratelimit-remaining-tokens", "retry-after")
    return {"status": status, **{k: headers.get(k) for k in keep if headers.get(k) is not None}}


def decide(attempts: list[dict], probed: dict) -> list[str]:
    reasons = []
    if attempts:
        reasons.append(f"a real-eval batch already started in the last 24 h ({attempts[0]['started_at']}, "
                       f"{attempts[0]['file']}): at most one a day")
    status = probed.get("status")
    if status == 429:
        reasons.append(f"Groq is rate-limiting this organisation (429, retry-after {probed.get('retry-after', '?')} s): "
                       "the daily tokens are probably used up")
    elif status != 200:
        reasons.append(f"the Groq probe failed ({status or probed.get('error')})")
    else:
        left = probed.get("x-ratelimit-remaining-requests")
        if left is None or not left.isdigit() or int(left) < MIN_REQUESTS_LEFT:
            reasons.append(f"only {left} Groq requests left today (need {MIN_REQUESTS_LEFT}: one query, "
                           f"plus {RESERVE_REQUESTS} kept for the live demo)")
    return reasons


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--history", type=Path, required=True, help="deploy/eval_gate/history on the eval-history branch")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    key = os.environ.get("GROQ_API_KEY", "")
    if not key:
        print("::error::GROQ_API_KEY is not set")
        return 1
    now = dt.datetime.now(dt.timezone.utc)
    attempts = recent_attempts(args.history, now)
    probed = probe(key)
    reasons = decide(attempts, probed)
    left = probed.get("x-ratelimit-remaining-requests")
    report = {"checked_at": now.isoformat(timespec="seconds"), "recent_attempts": attempts, "probe": probed,
              "go": not reasons, "reasons": reasons,
              "requests_left": int(left) if left and left.isdigit() else None,
              "note": "The eval runs in daily batches; a batch stops while the reserve for the live demo is intact."}
    if args.out:
        args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    if os.environ.get("GITHUB_OUTPUT"):  # for the release workflow's real-eval job
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(f"requests_left={report['requests_left'] or ''}\n")
    print(json.dumps(report, indent=2))
    for r in reasons:
        print(f"::error::quota check: {r}")
    return 0 if not reasons else 1


if __name__ == "__main__":
    sys.exit(main())
