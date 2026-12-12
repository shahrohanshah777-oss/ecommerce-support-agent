"""Deploy one image digest to a Render service through its deploy hook.

    RENDER_DEPLOY_HOOK=<hook url> python deploy/render_deploy.py ghcr.io/owner/repo@sha256:...

The hook URL (from the service's Settings > Deploy Hook) contains the service's key, so
it is read from the environment and never printed. Render requires imgURL to name the
service's own image: only the tag or digest may differ. A digest, unlike a tag, can't
be moved, so what passed staging is exactly what production gets.

Prints the deploy ID Render returns (HTTP 200), or notes that another deploy was in
progress (HTTP 202, no ID). Whether the deploy succeeded is checked separately by
polling the service's /version (deploy/smoke_test.py): Render offers no keyless status.
Standard library only.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def main() -> int:
    if len(sys.argv) != 2 or "@sha256:" not in sys.argv[1]:
        print("usage: render_deploy.py <image>@sha256:<digest>", file=sys.stderr)
        return 2
    image_ref = sys.argv[1]
    hook = os.environ.get("RENDER_DEPLOY_HOOK", "")
    if not hook:
        print("::error::RENDER_DEPLOY_HOOK is not set for this environment")
        return 1
    url = f"{hook}&imgURL={urllib.parse.quote(image_ref, safe='')}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="POST"), timeout=60) as r:
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:  # report the status only: the URL holds the key
        print(f"::error::Render refused the deploy hook: HTTP {e.code} {e.read()[:300]!r}")
        return 1
    deploy_id = None
    if status == 200:
        try:
            deploy_id = json.loads(body or b"{}").get("deploy", {}).get("id")
        except json.JSONDecodeError:
            pass
    print(f"Render accepted the deploy of {image_ref} (HTTP {status}, deploy "
          f"{deploy_id or 'id not given: another deploy was in progress'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
