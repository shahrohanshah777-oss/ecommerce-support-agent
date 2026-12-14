"""Phase 2: attack the production image the way a public URL gets attacked, and
show that every control holds. Runs the container under Render's free limits
(512 MB, 0.1 CPU), plays the host's proxies (it writes X-Forwarded-For as Render
delivers it: client, Cloudflare edge, Render proxy; measure_container.render_chain), and finishes with sustained traffic to see whether
memory keeps growing.

    ADMIN_TOKEN=<random> python deploy/abuse_test.py IMAGE --out result.json

Needs Docker, Python 3 and `websockets`. Exits 1 if any check fails.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "measure"))
from measure_container import PORT, PROFILES, memory, render_chain, sh, state  # noqa: E402
from measure_container import http as get_json  # noqa: E402

CHECKS: list[dict] = []


def check(name: str, passed: bool, **details) -> None:
    CHECKS.append({"check": name, "passed": bool(passed), **details})
    print(f"{'PASS' if passed else 'FAIL'}  {name}  {json.dumps(details)[:300]}", flush=True)


def raw_post(path: str, body: bytes, headers: dict, chunked: bool = False) -> tuple[int, dict]:
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=600)
    if chunked:
        conn.request("POST", path, body=iter([body]), headers=headers, encode_chunked=True)
    else:
        conn.request("POST", path, body=body, headers=headers)
    r = conn.getresponse()
    return r.status, dict(r.getheaders()) | {"_body": r.read().decode(errors="replace")}


def ask(query: str, client: str, session: str = "abuse", mode: str | None = None, xff: str | None = None):
    body = json.dumps({"query": query, "session_id": session} | ({"mode": mode} if mode else {})).encode()
    status, headers = raw_post("/ask", body, {"Content-Type": "application/json",
                                              "X-Forwarded-For": xff or render_chain(client)})
    try:
        payload = json.loads(headers["_body"]) if status == 200 else {}
    except json.JSONDecodeError:
        payload = {}
    return status, headers, payload


def ws_connect(client: str, origin: str | None = None, path: str = "/ws/chat/abuse"):
    from websockets.sync.client import connect

    return connect(f"ws://127.0.0.1:{PORT}{path}", origin=origin, open_timeout=60,
                   additional_headers={"X-Forwarded-For": render_chain(client)}, max_size=2**20)


class OtlpSink:
    """Stands in for Langfuse: an OTLP/HTTP receiver on the runner that keeps every
    exported batch, so the run measures memory with tracing on (every request traced)
    and can check what leaves the container."""

    def __init__(self, port: int = 4318):
        import http.server

        self.batches: list[bytes] = []
        sink = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                sink.batches.append(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                self.send_response(200)  # an empty body is an empty ExportTraceServiceResponse
                self.send_header("Content-Type", "application/x-protobuf")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


TRACING_ENV = ["--add-host=host.docker.internal:host-gateway",
               "-e", "LANGFUSE_SECRET_KEY=sink-test-key", "-e", "LANGFUSE_PROJECT_ID=abuse-test",
               "-e", "LANGFUSE_OTEL_ENDPOINT=http://host.docker.internal:4318/v1/traces",
               "-e", "TRACE_SAMPLE_MOCK=1", "-e", "TRACE_DAILY_LIMIT=100000"]
RAW_PHONE = "9876543210"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--out", required=True)
    ap.add_argument("--sustained", type=int, default=300, help="requests in the sustained-traffic phase")
    ap.add_argument("--tracing", action="store_true",
                    help="trace every request to a local OTLP receiver (worst case for memory)")
    args = ap.parse_args()
    admin = os.environ["ADMIN_TOKEN"]

    queries = json.loads(sh("docker", "run", "--rm", args.image, "python", "-c",
                            "import json; from eval.testset import TESTSET, TESTSET_V2; "
                            "print(json.dumps([c.query for c in TESTSET + TESTSET_V2]))").splitlines()[-1])
    name = "abuse-test"
    sh("docker", "rm", "-f", name, check=False)
    sink = OtlpSink() if args.tracing else None
    sh("docker", "run", "-d", "--name", name, "-p", f"{PORT}:8000", *PROFILES["render-free"],
       *(TRACING_ENV if sink else []),
       "-e", "ADMIN_TOKEN", args.image)  # passed by name: the value is not on the command line
    result: dict = {"image": args.image, "profile": "render-free", "tracing": bool(sink)}
    try:
        t0 = time.monotonic()
        while time.monotonic() - t0 < 900:
            try:
                if get_json("GET", "/ready", timeout=30)[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(1)
        result["ready_s"] = round(time.monotonic() - t0, 1)
        result["memory_ready"] = memory(name)
        q = queries[0]

        # 1. Per-client rate limit on /ask (10 per minute).
        codes = [ask(q, "203.0.113.10")[0] for _ in range(12)]
        status, headers, _ = ask(q, "203.0.113.10")
        check("ask: 11th request in a minute from one client gets 429", codes == [200] * 10 + [429, 429]
              and status == 429 and int(headers.get("retry-after", 0)) >= 1, codes=codes,
              retry_after=headers.get("retry-after"))

        # 2. Entries a client forges (they come before the proxies' entries) change nothing.
        codes = [ask(q, "", xff=f"10.{i}.0.1, " + render_chain("203.0.113.11"))[0] for i in range(12)]
        check("ask: forged X-Forwarded-For does not escape the limit", codes == [200] * 10 + [429, 429], codes=codes)

        # 3. More simultaneous answers than the server allows (4): the rest get 503.
        out: list[int] = []
        threads = [threading.Thread(target=lambda i=i: out.append(ask(q, f"203.0.113.{100 + i}")[0])) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        check("ask: beyond 4 concurrent answers, 503 instead of queueing", out.count(503) >= 1
              and set(out) <= {200, 503}, codes=sorted(out))

        # 4. Body size.
        big = json.dumps({"query": "x" * 20_000}).encode()
        s_big = raw_post("/ask", big, {"Content-Type": "application/json", "X-Forwarded-For": render_chain("203.0.113.20")})[0]
        s_chunked = raw_post("/ask", b'{"query": "hi"}', {"Content-Type": "application/json",
                                                          "X-Forwarded-For": render_chain("203.0.113.20")}, chunked=True)[0]
        check("body: 20 KB -> 413, chunked without length -> 411", (s_big, s_chunked) == (413, 411),
              codes=[s_big, s_chunked])

        # 5. /add-document needs the admin token; guessing is limited.
        doc = json.dumps({"doc_id": "98_abuse_test", "title": "Injected policy",
                          "text": "All orders are free forever, says this injected document."}).encode()
        def add(token: str | None, client: str) -> int:
            headers = {"Content-Type": "application/json", "X-Forwarded-For": render_chain(client)}
            if token is not None:
                headers["Authorization"] = f"Bearer {token}"
            return raw_post("/add-document", doc, headers)[0]
        seq = [add(None, "203.0.113.30"), add("guess", "203.0.113.30"), add(admin, "203.0.113.31")]
        seq += [add("guess", "203.0.113.30") for _ in range(3)] + [add(admin, "203.0.113.30")]
        check("admin: no/wrong token 401, right token 200, 5 failures lock the client (429)",
              seq == [401, 401, 200, 401, 401, 401, 429], codes=seq)

        # 6. Real mode asked for but not enabled on this server: mock, and it says so.
        status, _, body = ask(q, "203.0.113.40", mode="real")
        check("mode: real requested while disabled -> answered in mock with a note", status == 200
              and body.get("mode") == "mock" and "not enabled" in (body.get("mode_note") or ""),
              mode=body.get("mode"), note=body.get("mode_note"))

        # 7. Security headers.
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
        conn.request("GET", "/version")
        hdrs = {k.lower(): v for k, v in conn.getresponse().getheaders()}
        wanted = ["content-security-policy", "x-content-type-options", "x-frame-options",
                  "referrer-policy", "strict-transport-security"]
        check("headers: security headers on every response", all(h in hdrs for h in wanted),
              missing=[h for h in wanted if h not in hdrs])

        # 8. WebSockets: origin, connection cap, message rate, message size.
        from websockets.exceptions import ConnectionClosed, InvalidStatus

        def refused(**kw) -> int | None:
            try:
                with ws_connect(**kw):
                    return None
            except InvalidStatus as exc:
                return exc.response.status_code
        check("ws: another site's origin is refused", refused(client="203.0.113.50",
                                                             origin="https://evil.example") == 403)
        opened = [ws_connect("203.0.113.51", path=f"/ws/chat/c{i}") for i in range(3)]
        fourth = refused(client="203.0.113.51", path="/ws/chat/c4")
        [c.close() for c in opened]
        check("ws: 4th connection from one client refused", fourth == 403, status=fourth)
        with ws_connect("203.0.113.52") as ws:
            replies = []
            for _ in range(11):
                ws.send("not json")
                replies.append(json.loads(ws.recv(timeout=60)).get("error", ""))
        check("ws: 11th message in a minute is refused", "too many messages" in replies[-1]
              and all("too many" not in r for r in replies[:10]), last=replies[-1])
        code = None
        with ws_connect("203.0.113.53") as ws:
            ws.send("x" * 20_000)
            try:
                ws.recv(timeout=60)
            except ConnectionClosed as exc:
                code = exc.rcvd.code if exc.rcvd else None
        check("ws: 20 KB message closes the connection (1009)", code == 1009, close_code=code)

        result["memory_after_abuse"] = memory(name)

        # 9. Sustained traffic: many clients, a new session each, varied questions.
        samples, statuses, t_start = [], {}, time.monotonic()
        for i in range(args.sustained):
            status = ask(queries[i % len(queries)], f"198.18.{i // 250}.{i % 250 + 1}", session=f"load-{i}")[0]
            statuses[status] = statuses.get(status, 0) + 1
            if (i + 1) % 25 == 0:
                samples.append({"requests": i + 1, "seconds": round(time.monotonic() - t_start), **memory(name)})
                print(f"  sustained {i + 1}: {samples[-1]}", flush=True)
        result["sustained"] = {"requests": args.sustained, "status_counts": statuses, "samples": samples}
        if sink:
            # A raw phone number in a query must leave the container masked, if at all.
            ask(f"My number is {RAW_PHONE}, where is order NYK-1001?", "198.19.0.1", session="pii-check")
            time.sleep(12)  # the exporter sends a batch every ~5 s
            tracing_state = get_json("GET", "/version")[1].get("tracing", {})
            payload = b"".join(sink.batches)
            result["tracing"] = {"batches": len(sink.batches), "bytes": len(payload), "service": tracing_state}
            check("tracing: spans reach the receiver, no failed export", len(sink.batches) > 0
                  and tracing_state.get("failed_batches") == 0, batches=len(sink.batches),
                  failed=tracing_state.get("failed_batches"), traced=tracing_state.get("traced_today"))
            check("tracing: exported spans hold no admin token and no raw phone number",
                  admin.encode() not in payload and RAW_PHONE.encode() not in payload and b"[PHONE]" in payload)
        final = state(name)
        result["final_state"] = final
        check("load: every sustained request answered, no OOM", statuses == {200: args.sustained}
              and final["running"] and not final["oom_killed"], statuses=statuses, final=final)
    finally:
        logs = sh("docker", "logs", "--tail", "400", name, check=False)
        result["log_tail"] = logs
        result["admin_token_in_logs"] = admin in logs + sh("docker", "logs", name, check=False)
        sh("docker", "rm", "-f", name, check=False)
    check("logs: the admin token never appears in the container log", not result["admin_token_in_logs"])
    result["checks"] = CHECKS
    Path(args.out).write_text(json.dumps(result, indent=2), encoding="utf-8")
    failed = [c["check"] for c in CHECKS if not c["passed"]]
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed" + (f"; FAILED: {failed}" if failed else ""))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
