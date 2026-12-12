"""Markdown report of the CI image checks (.github/workflows/ci.yml, job "image").

Reads the files the job wrote to out/ and the step outcomes passed as environment
variables, and prints a table of checks, a marker line, then the eval gate's table.
The summary job splits on the marker. Standard library only.

    EVAL=success PIPAUDIT=failure ... python deploy/ci_report.py out
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

MARKER = "<!--EVAL-->"


def read(out: Path, name: str) -> str | None:
    p = out / name
    return p.read_text(encoding="utf-8").strip() if p.exists() else None


def load_json(out: Path, name: str) -> dict:
    text = read(out, name)
    try:
        return json.loads(text) if text else {}
    except json.JSONDecodeError:
        return {}


def verdict(step: str) -> str:
    return {"success": "passed", "skipped": "skipped"}.get(os.environ.get(step, ""), "**failed**")


def report(out: Path) -> str:
    rows = []
    size = read(out, "image_bytes")
    if size:
        rows.append(f"| Image build | built in {read(out, 'build_seconds') or '?'} s, "
                    f"{int(size) / 1e6:.0f} MB uncompressed |")
    else:
        rows.append("| Image build | **failed** |")

    rows.append(f"| Mock eval gate | {verdict('EVAL')} |")
    rows.append(f"| Allow-list in date (`deploy/security/allowlist.toml`) | {verdict('ALLOWLIST')} |")

    audit = load_json(out, "pip-audit.json")
    detail = ""
    if audit:
        found = [f"{d['name']} {d['version']}: {v['id']}" for d in audit.get("dependencies", [])
                 for v in d.get("vulns", [])]
        detail = f", {len(found)} not accepted" + (f" ({'; '.join(found[:5])})" if found else "")
    rows.append(f"| pip-audit {os.environ.get('PIP_AUDIT_VERSION', '')}, image's Python packages "
                f"| {verdict('PIPAUDIT')}{detail} |")

    trivy = load_json(out, "trivy.json")
    counts: dict[str, int] = {}
    for result in trivy.get("Results") or []:
        for v in result.get("Vulnerabilities") or []:
            counts[v["Severity"]] = counts.get(v["Severity"], 0) + 1
    found = ", ".join(f"{n} {s.lower()}" for s, n in sorted(counts.items())) or "none"
    rows.append(f"| Trivy {os.environ.get('TRIVY_VERSION', '')}, HIGH/CRITICAL with a fix "
                f"| {verdict('TRIVY')}, found: {found} |")

    gate = load_json(out, "eval_gate.json")
    eval_md = gate.get("markdown", "_The eval gate did not produce a report (see the image job log)._")
    return "\n".join(rows) + f"\n{MARKER}\n" + eval_md


if __name__ == "__main__":
    print(report(Path(sys.argv[1] if len(sys.argv) > 1 else "out")))
