"""Read deploy/security/allowlist.toml and turn it into scanner arguments.

    python deploy/security/allowlist.py check [--freeze pip-freeze.txt]
        Fails (exit 1) if an entry is malformed or past its review_by date. With
        --freeze, also warns when an entry's package version is no longer the one in
        the image (the entry may be stale: re-check it).
    python deploy/security/allowlist.py pip-audit-args
        Prints "--ignore-vuln ID" for every accepted advisory, for pip-audit.
    python deploy/security/allowlist.py trivyignore OUT
        Writes a .trivyignore file (one ID per line) for Trivy's --ignorefile.

Standard library only (tomllib), so it runs on the CI runner without installing anything.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
import tomllib
from pathlib import Path

ALLOWLIST = Path(__file__).with_name("allowlist.toml")
REQUIRED = {"ids": list, "package": str, "version": str, "review_by": dt.date, "added": dt.date, "reason": str}


def load(path: Path = ALLOWLIST) -> list[dict]:
    return tomllib.loads(path.read_text(encoding="utf-8")).get("accept", [])


def problems(entries: list[dict], today: dt.date) -> list[str]:
    out = []
    for i, e in enumerate(entries, 1):
        name = f"entry {i} ({', '.join(e.get('ids', [])[:1]) or 'no id'})"
        for key, kind in REQUIRED.items():
            if not isinstance(e.get(key), kind) or not e.get(key):
                out.append(f"{name}: '{key}' missing or not a {kind.__name__}")
        if isinstance(e.get("review_by"), dt.date) and e["review_by"] < today:
            out.append(f"{name}: review date {e['review_by']} has passed. Re-check the advisory: upgrade "
                       f"{e.get('package')} or extend review_by with a fresh reason.")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("check")
    check.add_argument("--freeze", type=Path, help="pip freeze of the image, to spot stale entries")
    sub.add_parser("pip-audit-args")
    trivy = sub.add_parser("trivyignore")
    trivy.add_argument("out", type=Path)
    args = ap.parse_args()
    entries = load()

    if args.cmd == "check":
        found = problems(entries, dt.datetime.now(dt.timezone.utc).date())
        for p in found:
            print(f"::error::allowlist: {p}")
        if args.freeze:
            installed = {}
            for line in args.freeze.read_text(encoding="utf-8").splitlines():
                if "==" in line:
                    name, version = line.split("==", 1)
                    installed[name.strip().lower().replace("_", "-")] = version.strip()
            for e in entries:
                have = installed.get(str(e.get("package", "")).lower().replace("_", "-"))
                if have != e.get("version"):
                    print(f"::warning::allowlist: {e['ids'][0]} was accepted for {e['package']} {e['version']}, "
                          f"the image has {have or 'no such package'}: re-check or remove the entry")
        print(f"allowlist: {len(entries)} accepted advisories, {len(found)} problem(s)")
        return 1 if found else 0
    if args.cmd == "pip-audit-args":
        print(" ".join(f"--ignore-vuln {i}" for e in entries for i in e["ids"]))
        return 0
    lines = ["# Generated from deploy/security/allowlist.toml by deploy/security/allowlist.py: do not edit."]
    for e in entries:
        lines.append(f"# {e['package']} {e['version']}, review by {e['review_by']}")
        lines += e["ids"]
    args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
