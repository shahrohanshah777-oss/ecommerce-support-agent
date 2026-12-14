"""Phase 0: measure a built image the way a host would run it.

Runs on the CI runner (needs only Docker, Python 3 and the `websockets`
package). For one image and one resource profile it:

  1. starts the container and times `docker run` -> first 200 from GET /health
     (cold start, with the model and index already baked into the image);
  2. records memory after startup, after a mock POST /ask, after 10 more
     /ask requests and after a 2-turn WebSocket chat. Two views of memory:
       - process RSS of uvicorn (PID 1): current VmRSS and peak VmHWM;
       - the container cgroup: memory.current / memory.peak (what a host's
         memory limit is enforced against; includes page cache) and the
         anonymous-memory part from memory.stat;
  3. records per-request latency (first request separately: it loads the
     embedding model) and whether the container was OOM-killed.

    python deploy/measure/measure_container.py IMAGE --label baseline \
        --profile unconstrained|render-free --out result.json
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import time
import urllib.error
import urllib.request

PORT = 8000
PROFILES = {
    # Plenty of resources: the app's natural footprint.
    "unconstrained": [],
    # Render's free web service as documented on 2026-12-11: 512 MB RAM, 0.1 CPU.
    # --memory-swap equal to --memory means no swap, so going over 512 MB is an OOM kill.
    "render-free": ["--memory=512m", "--memory-swap=512m", "--cpus=0.1"],
}
STARTUP_TIMEOUT_S = 900  # Render cancels a deploy whose health check fails for 15 minutes


def sh(*cmd: str, check: bool = True) -> str:
    return subprocess.run(cmd, check=check, capture_output=True, text=True).stdout.strip()


def memory(container: str) -> dict:
    script = ("cat /sys/fs/cgroup/memory.current /sys/fs/cgroup/memory.peak; "
              "grep -E '^(anon|file) ' /sys/fs/cgroup/memory.stat; "
              "grep -E '^(VmRSS|VmHWM):' /proc/1/status")
    out = sh("docker", "exec", container, "sh", "-c", script, check=False).split("\n")
    try:
        mb = lambda b: round(int(b) / 2**20, 1)  # noqa: E731
        stat = dict(line.split() for line in out[2:4])
        proc = {line.split()[0][:-1]: round(int(line.split()[1]) / 1024, 1) for line in out[4:6]}
        return {"cgroup_current_mb": mb(out[0]), "cgroup_peak_mb": mb(out[1]),
                "cgroup_anon_mb": mb(stat["anon"]), "cgroup_file_mb": mb(stat["file"]),
                "process_rss_mb": proc["VmRSS"], "process_peak_rss_mb": proc["VmHWM"]}
    except (IndexError, KeyError, ValueError):
        return {"error": "could not read memory (container stopped?)", "raw": out}


_requests_sent = 0
_hops_sent = 0


def render_chain(client: str) -> str:
    """X-Forwarded-For as Render's proxies deliver it (measured on staging, 2026-12-14):
    the client's address, then a Cloudflare edge, then Render's proxy; the last two
    differ from request to request. Hence TRUSTED_PROXY_HOPS=3 in deploy/Dockerfile.
    Anything the client itself sends comes before these three entries."""
    global _hops_sent
    _hops_sent += 1
    return f"{client}, 104.16.{_hops_sent % 250}.{_hops_sent % 7 + 1}, 10.{_hops_sent % 200}.0.{_hops_sent % 5 + 1}"


def http(method: str, path: str, body: dict | None = None, timeout: float = 600,
         client: str | None = None) -> tuple[int, dict, float]:
    """Acts as the host's proxies: each request comes from its own client address
    (TEST-NET-2 range) inside Render's X-Forwarded-For chain (render_chain), so the
    per-client rate limits of the production image (Phase 2) don't throttle a
    measurement run."""
    global _requests_sent
    _requests_sent += 1
    client = client or f"198.51.100.{_requests_sent % 250 + 1}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json", "X-Forwarded-For": render_chain(client)})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}"), (time.perf_counter() - t0) * 1000
    except urllib.error.HTTPError as e:
        return e.code, {}, (time.perf_counter() - t0) * 1000


def state(container: str) -> dict:
    raw = sh("docker", "inspect", "-f", "{{json .State}}", container, check=False)
    s = json.loads(raw) if raw else {}
    return {"running": s.get("Running"), "oom_killed": s.get("OOMKilled"), "exit_code": s.get("ExitCode")}


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(round(p * (len(ordered) - 1))))], 1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--label", required=True)
    ap.add_argument("--profile", choices=PROFILES, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--asks", type=int, default=11, help="POST /ask requests in total (first + warm)")
    ap.add_argument("--no-websocket", action="store_true")
    ap.add_argument("--pause-s", type=float, default=0.0,
                    help="wait between requests (real-LLM mode: stay under Groq's tokens/minute)")
    ap.add_argument("--pass-env", action="append", default=[],
                    help="NAME of a runner environment variable to pass into the container "
                         "(docker -e NAME: the value never appears on a command line)")
    ap.add_argument("--set-env", action="append", default=[], help="NAME=value for the container")
    ap.add_argument("--ask-mode", choices=("mock", "real"),
                    help="send this per-request mode with each /ask (Phase 2 production app) and "
                         "record the mode that answered, plus the quota guard's /limits before and after")
    args = ap.parse_args()

    # Queries come from the image itself, so the host needs no app dependencies.
    queries = json.loads(sh("docker", "run", "--rm", args.image, "python", "-c",
                            "import json; from eval.testset import TESTSET; "
                            "print(json.dumps([c.query for c in TESTSET]))").splitlines()[-1])

    name = f"measure-{args.label}-{args.profile}"
    sh("docker", "rm", "-f", name, check=False)
    env_args = [a for n in args.pass_env for a in ("-e", n)] + [a for kv in args.set_env for a in ("-e", kv)]
    result: dict = {"label": args.label, "profile": args.profile, "docker_args": PROFILES[args.profile],
                    "env_passed": args.pass_env, "env_set": args.set_env}

    t0 = time.monotonic()
    sh("docker", "run", "-d", "--name", name, "-p", f"{PORT}:8000", *PROFILES[args.profile], *env_args,
       args.image)
    healthy = False
    while time.monotonic() - t0 < STARTUP_TIMEOUT_S:
        try:
            if http("GET", "/health", timeout=5)[0] == 200:
                healthy = True
                break
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            pass
        if not state(name)["running"]:
            break
        time.sleep(0.25)
    result["cold_start_to_health_s"] = round(time.monotonic() - t0, 1) if healthy else None
    # Images with a readiness endpoint (deploy/Dockerfile): time until it reports ready.
    # Images without one answer 404 and are skipped. The last status seen is recorded
    # so a missing number can be explained.
    if healthy:
        status = None
        while time.monotonic() - t0 < STARTUP_TIMEOUT_S and state(name)["running"]:
            try:
                status, body, _ = http("GET", "/ready", timeout=30)
                result["ready_last_body"] = body
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
                status = type(exc).__name__
            if status == 200:
                result["cold_start_to_ready_s"] = round(time.monotonic() - t0, 1)
            if status in (200, 404):
                break
            time.sleep(0.25)
        result["ready_last_status"] = status
    result["memory_after_startup"] = memory(name)

    def ask_body(query: str, session_id: str) -> dict:
        body = {"query": query, "session_id": session_id}
        if args.ask_mode:
            body["mode"] = args.ask_mode
        return body

    def mode_fields(body: dict) -> dict:
        if not args.ask_mode:
            return {}
        return {k: body.get(k) for k in ("mode", "mode_requested", "mode_note", "llm_model", "grounded")}

    if healthy and args.ask_mode:
        result["limits_before"] = http("GET", "/limits", timeout=30)[1].get("real_mode")

    if healthy:
        try:
            status, body, ms = http("POST", "/ask", ask_body(queries[0], "m-0"))
            result["first_ask"] = {"status": status, "latency_ms": round(ms, 1),
                                   "pipeline_status": body.get("status"), "answer_chars": len(body.get("answer", "")),
                                   **mode_fields(body)}
            result["memory_after_first_ask"] = memory(name)

            warm = []
            for i, q in enumerate(queries[1:args.asks], start=1):
                time.sleep(args.pause_s)
                status, body, ms = http("POST", "/ask", ask_body(q, f"m-{i}"))
                warm.append({"status": status, "latency_ms": round(ms, 1), "pipeline_status": body.get("status"),
                             **mode_fields(body)})
            lat = [w["latency_ms"] for w in warm if w["status"] == 200]
            result["warm_ask"] = {"requests": len(warm), "ok": len(lat),
                                  "p50_ms": round(statistics.median(lat), 1) if lat else None,
                                  "p95_ms": pct(lat, 0.95) if lat else None,
                                  "max_ms": max(lat) if lat else None}
            if args.ask_mode:  # which mode answered each request, and why not the one asked for
                result["warm_ask"]["detail"] = warm
            result[f"memory_after_{args.asks}_asks"] = memory(name)
            if args.ask_mode:
                # Tokens the guard charged = provider-reported usage (or the reserve if none).
                result["limits_after"] = http("GET", "/limits", timeout=30)[1].get("real_mode")
            if args.no_websocket:
                raise StopIteration  # skip the chat; memory and state are still recorded below

            from websockets.sync.client import connect
            turns = []
            with connect(f"ws://127.0.0.1:{PORT}/ws/chat/measure-ws", open_timeout=60) as ws:
                for q in ("Where is my order NYK-1009?", "How many days do I have to return it?"):
                    t = time.perf_counter()
                    ws.send(json.dumps({"query": q}))
                    reply = json.loads(ws.recv(timeout=600))
                    turns.append({"latency_ms": round((time.perf_counter() - t) * 1000, 1),
                                  "status": reply.get("status")})
            result["websocket_chat"] = turns
            result["memory_after_websocket"] = memory(name)
        except StopIteration:
            pass
        except Exception as exc:  # record, don't crash: an OOM kill shows up here
            result["error"] = f"{type(exc).__name__}: {exc}"

    result["final_state"] = state(name)
    logs = subprocess.run(["docker", "logs", "--tail", "15", name], capture_output=True, text=True)
    # Provider errors quote the account's organisation ID: not a secret, but not ours to publish.
    result["log_tail"] = re.sub(r"org_[A-Za-z0-9]+", "org_[redacted]", (logs.stdout + logs.stderr)[-3000:])
    sh("docker", "rm", "-f", name, check=False)

    with open(args.out, "w") as f:
        json.dump(result, f, indent=2)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
