"""Game day probe: GET production /version every 2 s and log time, HTTP status, git SHA and
response time (ms), one line per request. Usage: python probe.py <minutes> <log file>."""
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

U = "https://ecommerce-support-agent-v9cn.onrender.com/version"
end = time.time() + float(sys.argv[1]) * 60
out = open(sys.argv[2], "a", encoding="utf-8")
while time.time() < end:
    t0 = time.time()
    now = datetime.now(timezone.utc).strftime("%H:%M:%S")
    try:
        req = urllib.request.Request(U, headers={"User-Agent": "game-day-probe"})
        with urllib.request.urlopen(req, timeout=20) as r:
            sha = json.load(r).get("git_sha", "")[:7]
            code = r.status
    except urllib.error.HTTPError as e:
        sha, code = "", e.code
    except Exception as e:  # noqa: BLE001 - a timeout or refused connection is a data point
        sha, code = type(e).__name__, "ERR"
    out.write(f"{now} {code} {sha} {int((time.time() - t0) * 1000)}\n")
    out.flush()
    time.sleep(max(0, 2 - (time.time() - t0)))
