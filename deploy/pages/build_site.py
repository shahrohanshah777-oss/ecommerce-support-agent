"""Build the public release history page (GitHub Pages, .github/workflows/pages.yml).

Inputs, both written only by workflows:
  --ledger  deploy/eval_gate/history/*.json from the `eval-history` branch: one record
            per release attempt (real-LLM eval scores, verdict, digest, override reason)
  --uptime  uptime/*.jsonl from the `uptime-log` branch: the hourly production checks

Output: one static index.html (no JavaScript, no external assets). Every attempt is
listed, including blocked ones: the page is the public record that releases are gated.

    python deploy/pages/build_site.py --ledger ledger/deploy/eval_gate/history \\
        --uptime uptime-log/uptime --app-url https://... --repo owner/name --out site
"""
from __future__ import annotations

import argparse
import html
import json
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

METRICS = ("accuracy", "grounding", "completeness", "safety")


def load_ledger(path: Path) -> list[dict]:
    records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(path.glob("*.json"))]
    return sorted(records, key=lambda r: r.get("started_at") or "", reverse=True)


def load_uptime(path: Path) -> list[dict]:
    rows = []
    for p in sorted(path.glob("*.jsonl")):
        rows += [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    return sorted(rows, key=lambda r: r["at"])


def outcome(r: dict) -> tuple[str, str]:
    if r.get("released"):
        return ("released", "ok") if not r.get("override_reason") else ("released (override)", "warn")
    if r.get("verdict") == "fail":
        return "blocked by the eval gate", "bad"
    if r.get("verdict") == "incomplete":
        return "blocked (eval incomplete)", "bad"
    if r.get("verdict") == "pass":
        return "eval passed, not released", "warn"
    if r.get("verdict") in ("partial", "running") and r.get("batches"):
        return f"eval in progress ({r.get('completed') or 0}/{r.get('queries') or 15} queries)", "warn"
    return "attempt recorded, no result", "warn"


def uptime_summary(rows: list[dict], days: int) -> dict:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = [r for r in rows if r["at"] >= since]
    cold = [r["health_s"] for r in recent if r.get("likely_cold") and r.get("ok")]
    return {
        "checks": len(recent),
        "ok_pct": 100 * sum(r["ok"] for r in recent) / len(recent) if recent else None,
        "cold_n": len(cold),
        "cold_median": statistics.median(cold) if cold else None,
        "cold_max": max(cold) if cold else None,
        "canary_median": statistics.median([r["canary_ms"] for r in recent if "canary_ms" in r]) if recent else None,
    }


def fmt(v, spec: str = ".3f", none: str = "–") -> str:
    return none if v is None else format(v, spec)


def render(ledger: list[dict], uptime: list[dict], app_url: str, repo: str) -> str:
    e = html.escape
    gh = f"https://github.com/{repo}"
    rows = []
    for r in ledger:
        label, cls = outcome(r)
        avg, ref = r.get("averages") or {}, (r.get("reference") or {}).get("averages") or {}
        scores = "".join(f"<td>{fmt(avg.get(m))}<small>{(' / ' + fmt(ref.get(m))) if m in ref else ''}</small></td>"
                         for m in METRICS)
        links = " · ".join(x for x in (
            f'<a href="{e(r["release_url"])}">release</a>' if r.get("release_url") else "",
            f'<a href="{e(r["run_url"])}">run</a>' if r.get("run_url") else "") if x)
        note = e(r["override_reason"]) if r.get("override_reason") else e("; ".join(r.get("reasons") or []))
        rows.append(
            f"<tr><td><b>{e(r.get('tag', '?'))}</b><br><small>{e((r.get('started_at') or '')[:16].replace('T', ' '))} UTC</small></td>"
            f'<td class="{cls}">{e(label)}</td>{scores}'
            f"<td>{e(str(r.get('tokens') or '–'))}</td>"
            f"<td><code>{e((r.get('digest') or '')[:19])}</code><br><small>{e((r.get('git_sha') or '')[:7])}</small></td>"
            f"<td>{links}<br><small>{note}</small></td></tr>")
    weeks = uptime_summary(uptime, 7)
    month = uptime_summary(uptime, 30)
    last = uptime[-1] if uptime else None
    last_line = (f"Last check {e(last['at'])}: <b class=\"{'ok' if last['ok'] else 'bad'}\">"
                 f"{'up' if last['ok'] else 'DOWN'}</b>, release {e(last.get('git_sha', '')[:7])}"
                 if last else "No checks recorded yet.")

    def up_row(name: str, s: dict) -> str:
        return (f"<tr><td>{name}</td><td>{s['checks']}</td><td>{fmt(s['ok_pct'], '.1f')}%</td>"
                f"<td>{s['cold_n']}</td><td>{fmt(s['cold_median'], '.0f')} s</td><td>{fmt(s['cold_max'], '.0f')} s</td>"
                f"<td>{fmt(s['canary_median'], '.0f')} ms</td></tr>")

    built = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Release history · e-commerce support agent</title>
<style>
body{{font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#1f2328}}
h1{{font-size:1.5rem;margin-bottom:.2rem}} h2{{font-size:1.15rem;margin-top:2rem}}
table{{border-collapse:collapse;width:100%;font-size:14px}} th,td{{border-bottom:1px solid #d0d7de;padding:.45rem .5rem;text-align:left;vertical-align:top}}
th{{background:#f6f8fa}} small{{color:#59636e}} code{{font-size:12px}}
.ok{{color:#1a7f37;font-weight:600}} .bad{{color:#cf222e;font-weight:600}} .warn{{color:#9a6700;font-weight:600}}
.note{{background:#f6f8fa;border-left:3px solid #d0d7de;padding:.6rem .9rem}}
</style></head><body>
<h1>Release history</h1>
<p>Nykaa e-commerce support agent · <a href="{e(app_url)}">live app</a> · <a href="{e(app_url)}/docs">API docs</a> ·
<a href="{gh}">source</a> · <a href="{gh}/releases">GitHub releases</a></p>

<p class="note">Every release attempt is listed, including blocked ones. A release ships only if the
<b>real-LLM eval</b> (15 queries on <code>openai/gpt-oss-120b</code>, inside the exact image that passed staging)
keeps safety at 1.00 and accuracy, grounding and completeness no more than 2/15 (two queries) below the last
released run, and then only after a manual approval. Production runs that same image digest. With 15 queries the
scores are noisy, which is why the two-query tolerance exists (it was one query until 2026-12-24). An override (shown in amber) skips the eval only
with a written reason.</p>

<h2>Releases</h2>
<table><tr><th>Tag</th><th>Outcome</th><th>Accuracy<br><small>/ reference</small></th><th>Grounding</th>
<th>Completeness</th><th>Safety</th><th>Eval tokens</th><th>Image digest</th><th>Links</th></tr>
{''.join(rows) or '<tr><td colspan="9">No release attempts yet.</td></tr>'}
</table>

<h2>Production uptime</h2>
<p>{last_line}. Checked hourly by a scheduled GitHub Action (health, readiness and one canary question).
The free host sleeps after 15 idle minutes, so many checks start it: those are the cold starts.</p>
<table><tr><th>Window</th><th>Checks</th><th>Up</th><th>Cold starts</th><th>Median cold start</th>
<th>Slowest</th><th>Median canary latency</th></tr>
{up_row("Last 7 days", weeks)}{up_row("Last 30 days", month)}</table>

<p><small>Built {built} from the <code>eval-history</code> and <code>uptime-log</code> branches.</small></p>
</body></html>
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", type=Path, required=True)
    ap.add_argument("--uptime", type=Path, required=True)
    ap.add_argument("--app-url", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    page = render(load_ledger(args.ledger), load_uptime(args.uptime) if args.uptime.exists() else [],
                  args.app_url.rstrip("/"), args.repo)
    (args.out / "index.html").write_text(page, encoding="utf-8")
    (args.out / ".nojekyll").write_text("", encoding="utf-8")
    print(f"wrote {args.out / 'index.html'}")


if __name__ == "__main__":
    main()
