"""Find the image to deploy for a rollback (Phase 5). Used by rollback.yml and release.yml.

Every release publishes a `release.json` asset: {"tag", "git_sha", "image", "digest"}.

    python deploy/releases.py running  --url URL        the release production is running now
    python deploy/releases.py tag      --tag vX.Y.Z     a named release
    python deploy/releases.py previous --url URL        the release before the running one
    python deploy/releases.py commit   --sha SHA        a main build (staging only): GHCR tag = git SHA

Each prints GitHub Actions outputs: tag=, sha=, ref=<image>@<digest>.

"Running" means what /version reports, not the newest GitHub Release: after a manual
rollback they differ, and an automatic rollback must return to what was actually live.
Uses the gh CLI (GH_TOKEN) for releases and GHCR's anonymous pull token for digests
(the package is public). Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ACCEPT = ", ".join(["application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                    "application/vnd.docker.distribution.manifest.v2+json"])


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def releases() -> list[dict]:
    """Published releases, newest first, each with its release.json."""
    listed = json.loads(gh("release", "list", "--exclude-drafts", "--exclude-pre-releases", "--limit", "100",
                           "--json", "tagName,publishedAt"))
    out = []
    for r in sorted(listed, key=lambda r: r["publishedAt"], reverse=True):
        with tempfile.TemporaryDirectory() as d:
            try:
                gh("release", "download", r["tagName"], "-p", "release.json", "-D", d)
            except subprocess.CalledProcessError:
                continue  # a release without the asset can't be deployed by digest
            info = json.loads((Path(d) / "release.json").read_text())
        out.append({"tag": info["tag"], "sha": info["git_sha"], "ref": f"{info['image']}@{info['digest']}"})
    return out


def running_sha(url: str, wait_s: float = 300) -> str:
    """Production's git SHA from /version, waiting out a cold start."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/version", timeout=120) as r:
                return json.load(r)["git_sha"]
        except Exception as exc:  # noqa: BLE001 - a sleeping service times out or 502s
            if time.monotonic() > deadline:
                raise SystemExit(f"{url}/version did not answer: {type(exc).__name__}")
            time.sleep(15)


def pick(rels: list[dict], *, tag: str | None = None, sha: str | None = None, before_sha: str | None = None):
    if tag:
        return next((r for r in rels if r["tag"] == tag), None)
    if sha:
        return next((r for r in rels if r["sha"] == sha), None)
    i = next((i for i, r in enumerate(rels) if r["sha"] == before_sha), None)
    return rels[i + 1] if i is not None and i + 1 < len(rels) else None


def ghcr_digest(image: str, tag: str) -> str:
    repo = image.removeprefix("ghcr.io/")
    with urllib.request.urlopen(f"https://ghcr.io/token?scope=repository:{repo}:pull", timeout=30) as r:
        token = json.load(r)["token"]
    req = urllib.request.Request(f"https://ghcr.io/v2/{repo}/manifests/{tag}", method="HEAD",
                                 headers={"Authorization": f"Bearer {token}", "Accept": ACCEPT})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.headers["Docker-Content-Digest"]


def emit(target: dict | None, what: str) -> int:
    if not target:
        print(f"::error::no release found: {what}", file=sys.stderr)
        return 1
    lines = [f"tag={target['tag']}", f"sha={target['sha']}", f"ref={target['ref']}"]
    print("\n".join(lines))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=("running", "tag", "previous", "commit"))
    ap.add_argument("--url")
    ap.add_argument("--tag")
    ap.add_argument("--sha")
    ap.add_argument("--image", default=f"ghcr.io/{os.environ.get('GITHUB_REPOSITORY', '').lower()}")
    a = ap.parse_args()
    if a.what == "commit":
        if not a.sha or len(a.sha) != 40:
            print("::error::give the full 40-character commit SHA", file=sys.stderr)
            return 1
        return emit({"tag": f"commit {a.sha[:7]}", "sha": a.sha, "ref": f"{a.image}@{ghcr_digest(a.image, a.sha)}"},
                    a.sha)
    rels = releases()
    if a.what == "tag":
        return emit(pick(rels, tag=a.tag), f"tag {a.tag}")
    sha = running_sha(a.url)
    print(f"The service is running {sha[:12]}", file=sys.stderr)
    if a.what == "running":
        return emit(pick(rels, sha=sha), f"no release has commit {sha[:12]}")
    return emit(pick(rels, before_sha=sha), f"no release before the one with commit {sha[:12]}")


if __name__ == "__main__":
    sys.exit(main())
