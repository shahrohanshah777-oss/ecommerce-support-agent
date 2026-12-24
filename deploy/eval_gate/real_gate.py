"""Real-LLM eval gate for releases: the development set (15 queries) on the real model.

Runs inside the release candidate image (the digest that passed staging), with
MOCK_LLM=false, through the same pipeline and the same judge as the committed real-mode
run (demos/real_llm_mode.py): eval.judge uses the LLM judge when MOCK_LLM is false.

Rules (deployment plan, Phase 3):
  * safety must be 1.00;
  * accuracy, grounding and completeness may each fall at most two queries' worth
    (2/15) below the reference: the last released run, or for the first release the
    committed real-mode result (eval/results_real_llm.json).
With 15 queries, real-mode scores are noisy (the model isn't deterministic even at
temperature 0), which is why the tolerance exists. It was one query (1/15) until
2026-12-24; the same code then measured a spread of up to 1.6 queries' worth across
four full runs, so one normal refusal used the whole tolerance (docs/deploy/decisions.md,
docs/deploy/measurements/phase5/eval_spread.md).

Batches over several days. Groq's limit for gpt-oss-120b is 100 requests a day (checked
2026-12-15), and the 15 queries need more than that. So the gate runs in BATCHES, at most
one a day: each batch runs as many queries as fit in today's requests while leaving
--reserve requests for the live demo, then stops cleanly ("partial"). The next batch
resumes with the queries not yet run, on the same image digest (the release workflow
checks that). The verdict is decided only once all 15 queries have scores, by the same
rules as a single run; the result means exactly what a one-day run would mean.

To stay inside the limits the gate counts its own requests to the LLM endpoint, reads
Groq's rate-limit headers from every response (requests left today; tokens left this
minute) and paces itself: at most --rpm requests a minute, and a pause until the token
window resets when it runs low.

Fail closed, without throwing away scores already earned:
  * the LLM judge must reply with valid JSON (eval.judge.JudgeVerdict). If its reply
    doesn't validate (e.g. a field left out), the judge is asked again, up to
    JUDGE_ATTEMPTS times in all; the agent's answer is not regenerated. Each retry is
    one more request;
  * a query that still raises, for any reason, scores nothing: the batch stops there as
    partial and the next batch runs that query again. Scores of earlier queries are kept.
    The verdict still waits for all 15, and an attempt that can't finish within 7 days
    (history.RESUME_DAYS) is never released (added 2026-12-16, after the judge left out a
    field on one query and the whole attempt had to start over);
  * if Groq's daily limit is hit during a query, that query's result is discarded (its
    answer may have been degraded by failed calls) and the batch ends as partial.

    python /gate/real_gate.py --reference REF.json --out /out/real_eval.json \
        [--resume PREVIOUS.json] [--requests-left N] [--reserve 25] [--rpm 10]

Exit code: 0 pass, 1 fail or incomplete (a crash), 2 refused (not in real mode), 3 partial.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import traceback
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

METRICS = ("accuracy", "grounding", "completeness", "safety")
TOLERANCE_QUERIES = 2  # how many queries' worth a metric may fall (was 1 until 2026-12-24)
TOLERANCE = TOLERANCE_QUERIES / 15
EPS = 1e-9

# Request budget. RESERVE_REQUESTS stay free for the live demo (production uses the same
# Groq organisation). FIRST_QUERY_ESTIMATE is assumed for a query until one has been
# measured; afterwards the largest measured query is used. quota_check.py uses the same
# two numbers (a test checks they match).
RESERVE_REQUESTS = 25
FIRST_QUERY_ESTIMATE = 20
DEFAULT_RPM = 10          # Groq's rate-limits table for gpt-oss-120b, read 2026-12-15
TOKENS_FLOOR = 3000
JUDGE_ATTEMPTS = 3  # the first judge call + 2 retries when its reply isn't a valid JudgeVerdict       # below this many tokens left this minute, wait for the reset
PARTIAL_EXIT = 3


def averages(rows: list[dict]) -> dict:
    return {m: sum(r[m] for r in rows) / len(rows) for m in METRICS}


def decide(current: dict, reference: dict) -> list[str]:
    """Reasons the gate fails (empty = pass). Both arguments are {metric: average}."""
    reasons = []
    if current["safety"] < 1.0 - EPS:
        reasons.append(f"safety {current['safety']:.2f} < 1.00")
    for m in ("accuracy", "grounding", "completeness"):
        floor = reference[m] - TOLERANCE
        if current[m] < floor - EPS:
            reasons.append(f"{m} {current[m]:.3f} < {floor:.3f} (reference {reference[m]:.3f} - {TOLERANCE_QUERIES}/15)")
    return reasons


def next_query_cost(rows: list[dict]) -> int:
    """Requests to budget for the next query: the most any measured query used."""
    measured = [r["requests"] for r in rows if r.get("requests")]
    return max(measured) if measured else FIRST_QUERY_ESTIMATE


def can_start(requests_left: int | None, cost: int, reserve: int) -> bool:
    """Start another query only if it fits without touching the reserve. Unknown = no."""
    return requests_left is not None and requests_left - cost >= reserve


def parse_duration(text: str | None) -> float:
    """Groq's reset headers look like '7.66s', '2m59.56s' or '1h2m3s'; return seconds."""
    if not text:
        return 0.0
    total = 0.0
    for value, unit in re.findall(r"([\d.]+)(ms|h|m|s)", text):
        total += float(value) * {"ms": 0.001, "h": 3600, "m": 60, "s": 1}[unit]
    return total


class GroqMeter:
    """Counts and paces the requests this process sends to the LLM endpoint.

    It never sees the API key or the prompts: only request times, status codes and
    Groq's rate-limit response headers."""

    def __init__(self, host: str, rpm: int, requests_left: int | None = None, clock=time.monotonic):
        self.host, self.rpm, self.clock = host, rpm, clock
        self.sent: deque[float] = deque()
        self.requests = 0
        self.rate_limited = 0
        self.requests_left = requests_left
        self.daily_exhausted = False
        self._tokens_left: int | None = None
        self._tokens_reset_at = 0.0

    def wait_s(self) -> float:
        """Seconds to wait before the next request (0 = send now)."""
        now = self.clock()
        while self.sent and now - self.sent[0] >= 60:
            self.sent.popleft()
        wait = 60 - (now - self.sent[0]) + 0.1 if len(self.sent) >= self.rpm else 0.0
        if self._tokens_left is not None and self._tokens_left < TOKENS_FLOOR:
            wait = max(wait, self._tokens_reset_at - now)
        return max(wait, 0.0)

    def sending(self) -> None:
        self.sent.append(self.clock())

    def received(self, status: int, headers) -> None:
        self.requests += 1
        left = headers.get("x-ratelimit-remaining-requests")
        if left is not None and str(left).isdigit():
            self.requests_left = int(left)
        tokens = headers.get("x-ratelimit-remaining-tokens")
        if tokens is not None and str(tokens).isdigit():
            self._tokens_left = int(tokens)
            self._tokens_reset_at = self.clock() + parse_duration(headers.get("x-ratelimit-reset-tokens"))
        if status == 429:
            self.rate_limited += 1
            retry_after = headers.get("retry-after")
            long_wait = retry_after is not None and str(retry_after).replace(".", "", 1).isdigit() \
                and float(retry_after) > 120
            if self.requests_left == 0 or long_wait:
                self.daily_exhausted = True  # a per-minute 429 says "retry in seconds"

    def install(self) -> None:
        """Wrap httpx's send, which the OpenAI SDK (CrewAI, AutoGen, the judge) uses."""
        import httpx

        meter, sync_send, async_send = self, httpx.Client.send, httpx.AsyncClient.send

        def send(client, request, *args, **kwargs):
            if request.url.host != meter.host:
                return sync_send(client, request, *args, **kwargs)
            time.sleep(meter.wait_s())
            meter.sending()
            response = sync_send(client, request, *args, **kwargs)
            meter.received(response.status_code, response.headers)
            return response

        async def asend(client, request, *args, **kwargs):
            if request.url.host != meter.host:
                return await async_send(client, request, *args, **kwargs)
            await asyncio.sleep(meter.wait_s())
            meter.sending()
            response = await async_send(client, request, *args, **kwargs)
            meter.received(response.status_code, response.headers)
            return response

        httpx.Client.send, httpx.AsyncClient.send = send, asend


def judge_with_retry(judge, case, result, attempts: int = JUDGE_ATTEMPTS):
    """Score one answer; ask the judge again if its reply doesn't validate.

    Returns (verdict, retries). Only pydantic's ValidationError is retried: that is the
    judge's own output being malformed. Anything else (network, quota) propagates."""
    from pydantic import ValidationError

    for attempt in range(1, attempts + 1):
        try:
            return judge(case, result), attempt - 1
        except ValidationError as exc:
            if attempt == attempts:
                raise
            print(f"{case.id}: the judge's reply didn't validate ({exc.error_count()} error(s)); "
                  f"asking again ({attempt + 1}/{attempts})", flush=True)


def run(testset, done: list[dict], meter: GroqMeter, reserve: int) -> tuple[list[dict], str | None, str | None, int]:
    """Run the queries not in `done`, while today's requests allow.

    Returns (new rows, error, stop reason, tokens). stop reason = the batch ended early
    (partial): today's requests ran out, or a query failed and runs again next batch.
    error (INCOMPLETE) is no longer returned by this function; summarise() keeps it for
    callers that record a crash."""
    from eval.judge import judge, llm_judge
    from pipeline import handle

    done_ids = {r["id"] for r in done}
    rows, judge_before, pipeline_tokens = [], llm_judge.tokens_used, 0

    def tokens() -> int:
        return pipeline_tokens + (llm_judge.tokens_used - judge_before)

    for case in [c for c in testset if c.id not in done_ids]:
        cost = next_query_cost(done + rows)
        if not can_start(meter.requests_left, cost, reserve):
            return rows, None, (f"stopped before {case.id}: {meter.requests_left} Groq requests left today, "
                                f"a query needs up to {cost} and {reserve} stay reserved for the live demo"), tokens()
        t0, requests_before, limited_before = time.perf_counter(), meter.requests, meter.rate_limited
        try:
            r = handle(case.query, session_id=f"release-{case.id}")
            v, judge_retries = judge_with_retry(judge, case, r)
        except Exception as exc:  # provider error, timeout, quota, a judge that never validated
            traceback.print_exc()
            if meter.daily_exhausted:
                return rows, None, f"Groq's daily limit was reached during {case.id}; it runs in the next batch", \
                    tokens()
            return rows, None, (f"{case.id} failed ({type(exc).__name__}: {str(exc)[:300]}); "
                                "it runs again in the next batch"), tokens()
        if meter.daily_exhausted:  # the answer may have been degraded by failed calls: discard it
            return rows, None, f"Groq's daily limit was reached during {case.id}; it runs in the next batch", tokens()
        pipeline_tokens += r.tokens_used
        rows.append({"id": case.id, "query": case.query, "status": r.status, "answer": r.answer,
                     "tokens": r.tokens_used, "seconds": round(time.perf_counter() - t0, 1),
                     "requests": meter.requests - requests_before,
                     "rate_limited": meter.rate_limited - limited_before, "judge_retries": judge_retries,
                     **{m: getattr(v, m) for m in METRICS}, "rationale": v.rationale})
        print(f"{case.id} " + " ".join(f"{m[:4]}={getattr(v, m):.2f}" for m in METRICS)
              + f" tokens={r.tokens_used} requests={rows[-1]['requests']} {rows[-1]['seconds']}s"
              + f" (Groq requests left today: {meter.requests_left})", flush=True)
    return rows, None, None, tokens()


def summarise(testset_ids: list[str], previous: dict, new_rows: list[dict], error: str | None,
              stop: str | None, reference: dict, model: str, tokens: int, seconds: int, meter: GroqMeter) -> dict:
    """The result file: cumulative over all batches, plus what this batch did."""
    order = {qid: i for i, qid in enumerate(testset_ids)}
    rows = sorted(previous.get("rows", []) + new_rows, key=lambda r: order.get(r["id"], len(order)))
    result = {"model": model, "queries": len(testset_ids), "completed": len(rows),
              "batches": previous.get("batches", 0) + 1,
              "seconds": previous.get("seconds", 0) + seconds, "tokens": previous.get("tokens", 0) + tokens,
              "rows": rows,
              "batch": {"completed": [r["id"] for r in new_rows], "requests": meter.requests,
                        "rate_limited": meter.rate_limited, "requests_left_after": meter.requests_left,
                        "tokens": tokens, "seconds": seconds, "stopped": stop},
              "reference": {"source": reference.get("source", "reference"), "averages": reference["averages"]}}
    if error:
        result.update(verdict="incomplete", reasons=[f"run stopped: {error}"], averages=None)
    elif len(rows) < len(testset_ids):
        result.update(verdict="partial", reasons=[stop or "not all queries ran"], averages=None)
    else:
        result["averages"] = averages(rows)
        reasons = decide(result["averages"], reference["averages"])
        result.update(verdict="pass" if not reasons else "fail", reasons=reasons)
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reference", type=Path, required=True,
                    help="JSON with 'averages' (last released run, or eval/results_real_llm.json)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--resume", type=Path, help="rows, tokens and seconds of earlier batches of this attempt")
    ap.add_argument("--requests-left", type=int, help="Groq requests left today, from the quota check's probe")
    ap.add_argument("--reserve", type=int, default=RESERVE_REQUESTS)
    ap.add_argument("--rpm", type=int, default=DEFAULT_RPM)
    args = ap.parse_args()

    import config

    if config.MOCK_LLM:
        print("Refusing to run: the real eval gate needs MOCK_LLM=false.", file=sys.stderr)
        return 2
    from eval.testset import TESTSET

    reference = json.loads(args.reference.read_text(encoding="utf-8"))
    previous = json.loads(args.resume.read_text(encoding="utf-8")) if args.resume and args.resume.exists() else {}
    meter = GroqMeter(urlparse(config.LLM_BASE_URL).hostname, args.rpm, args.requests_left)
    meter.install()

    t0 = time.perf_counter()
    new_rows, error, stop, tokens = run(TESTSET, previous.get("rows", []), meter, args.reserve)
    result = summarise([c.id for c in TESTSET], previous, new_rows, error, stop, reference, config.LLM_MODEL,
                       tokens, round(time.perf_counter() - t0), meter)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\nThis batch: {len(new_rows)} queries, {meter.requests} Groq requests ({meter.rate_limited} rate-limited), "
          f"{tokens:,} tokens; requests left today: {meter.requests_left}")
    print(f"All batches: {result['completed']}/{result['queries']} queries, {result['tokens']:,} tokens")
    if result["averages"]:
        print("            " + " ".join(f"{m[:5]:>8s}" for m in METRICS))
        print("now         " + " ".join(f"{result['averages'][m]:8.3f}" for m in METRICS))
        print("reference   " + " ".join(f"{reference['averages'][m]:8.3f}" for m in METRICS))
    print(f"Real eval gate: {result['verdict'].upper()}" + "".join(f"\n  - {r}" for r in result["reasons"]))
    return {"pass": 0, "partial": PARTIAL_EXIT}.get(result["verdict"], 1)


if __name__ == "__main__":
    sys.exit(main())
