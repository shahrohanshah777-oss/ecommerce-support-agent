"""Poll production /version every 2 s; log time, HTTP status, git_sha, latency. Runs for N minutes."""
import json
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone
U = "https://ecommerce-support-agent-v9cn.onrender.com/version"
end = time.time() + float(sys.argv[1]) * 60
out = open(sys.argv[2], "a", encoding="utf-8")
while time.time() < end:
    t0 = time.time(); now = datetime.now(timezone.utc).strftime("%H:%M:%S")
    try:
        with urllib.request.urlopen(urllib.request.Request(U, headers={"User-Agent": "game-day-probe"}), timeout=20) as r:
            sha = json.load(r).get("git_sha", "")[:7]; code = r.status
    except urllib.error.HTTPError as e:
        sha, code = "", e.code
    except Exception as e:
        sha, code = type(e).__name__, "ERR"
    out.write(f"{now} {code} {sha} {int((time.time()-t0)*1000)}\n"); out.flush()
    time.sleep(max(0, 2 - (time.time() - t0)))
