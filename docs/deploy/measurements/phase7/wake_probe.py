"""Ask for / as a browser would, every second, until the chat page loads. Usage: wake_probe.py <base_url> <log>"""
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone
base, log = sys.argv[1].rstrip("/"), sys.argv[2]
t0 = time.monotonic()
with open(log, "w", encoding="utf-8") as out:
    while time.monotonic() - t0 < 600:
        s = time.monotonic()
        try:
            r = urllib.request.urlopen(urllib.request.Request(base + "/", headers={"Accept": "text/html"}), timeout=150)
            st, body = r.status, r.read(4000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            st, body = e.code, e.read(4000).decode("utf-8", "replace")
        except Exception as e:
            st, body = 0, type(e).__name__
        kind = ("chat-page" if "/static/app.js" in body else "starting-page" if "Starting up" in body
                else "host-502-page" if st == 502 else "title=" + (body.split("<title>")[1].split("</title>")[0] if "<title>" in body else body[:40].replace("\n", " ")))
        line = f"{datetime.now(timezone.utc):%H:%M:%S} t={s - t0:6.1f}s HTTP {st} {time.monotonic() - s:6.2f}s {kind}"
        print(line, file=out, flush=True)
        if kind == "chat-page":
            break
        time.sleep(1)
