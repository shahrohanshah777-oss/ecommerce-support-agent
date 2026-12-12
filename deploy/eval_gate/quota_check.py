"""Can a real-LLM release eval run now? Fail closed if in doubt.

Groq's free tier limits gpt-oss-120b to 200,000 tokens per day, per organisation, over a
rolling window (a 429 on 2026-12-12 said "try again in 13m", not "at midnight"). One
release eval (15 queries plus the LLM judge) uses about 110,000-140,000 tokens. Groq
reports remaining requests per day and tokens per MINUTE in its response headers, but
publishes no remaining tokens per DAY, so the daily budget can't be read in advance.
The checks, all of which must pass:

  1. Ledger: no real eval was attempted in the last 24 hours (records on the
     eval-history branch, deploy/eval_gate/history/*.json; attempts that failed count
     too, because they spent tokens). At most one real eval a day, as the plan requires.
  2. Probe: one tiny request to Groq (a few tokens) succeeds, so the organisation isn't
     already rate-limited (a 429 here usually means the daily tokens are used up), and
     at least MIN_REQUESTS_LEFT requests remain today (the eval makes ~150 LLM calls).

If the probe passes but the daily tokens run out mid-eval anyway (the organisation is
also used elsewhere), real_gate.py stops at the first error and reports INCOMPLETE:
the release is still blocked, never approved on partial results.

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
MIN_REQUESTS_LEFT = 300
WINDOW = dt.timedelta(hours=24)


def recent_attempts(history: Path, now: dt.datetime) -> list[dict]:
    """Ledger entries of real evals attempted within the window (newest first)."""
    out = []
    for p in sorted(history.glob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
            at = dt.datetime.fromisoformat(rec["started_at"])
        except (ValueError, KeyError, json.JSONDecodeError):
            continue
        if rec.get("real_eval_attempted") and now - at < WINDOW:
            out.append({"file": p.name, "started_at": rec["started_at"], "verdict": rec.get("verdict")})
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
        reasons.append(f"a real eval was already attempted in the last 24 h ({attempts[0]['started_at']}, "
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
            reasons.append(f"only {left} Groq requests left today (need {MIN_REQUESTS_LEFT})")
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
    report = {"checked_at": now.isoformat(timespec="seconds"), "recent_attempts": attempts, "probe": probed,
              "go": not reasons, "reasons": reasons,
              "note": "Groq publishes no remaining tokens per day; a mid-run shortfall makes the eval INCOMPLETE."}
    if args.out:
        args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    for r in reasons:
        print(f"::error::quota check: {r}")
    return 0 if not reasons else 1


if __name__ == "__main__":
    sys.exit(main())
