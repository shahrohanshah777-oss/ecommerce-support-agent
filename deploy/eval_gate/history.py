"""The release eval ledger: one JSON record per release attempt, on the eval-history branch.

Records live in deploy/eval_gate/history/ on a separate branch, eval-history, because main
accepts changes only through pull requests and a release must record its own result. The
branch is append-only by convention: the release workflow adds and updates its own
record; nothing else writes there. It is also the source for the release history page.

    history.py start     --dir D --tag vX.Y.Z --sha S --image I --digest sha256:... --run-url U
                         [--override-reason TEXT]        -> prints the new record's path
    history.py finish    --record P --result real_eval.json
    history.py released  --record P --release-url U
    history.py reference --dir D --fallback eval/results_real_llm.json --out REF.json

`start` is called BEFORE a real eval begins, so an attempt that crashes still counts
against the one-real-eval-a-day rule (quota_check.py reads started_at and
real_eval_attempted). Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save(path: Path, record: dict) -> None:
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def start(a) -> Path:
    a.dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = a.dir / f"{stamp}_{a.tag}.json"
    override = (a.override_reason or "").strip() or None
    save(path, {"tag": a.tag, "git_sha": a.sha, "image": a.image, "digest": a.digest, "run_url": a.run_url,
                "started_at": now(), "finished_at": None, "real_eval_attempted": override is None,
                "override_reason": override, "verdict": "overridden" if override else "running",
                "reasons": [], "averages": None, "reference": None, "model": None, "tokens": None,
                "seconds": None, "released": False, "release_url": None})
    return path


def finish(a) -> None:
    record = load(a.record)
    result = load(a.result) if a.result.exists() else {"verdict": "incomplete",
                                                       "reasons": ["the eval produced no result file"]}
    record.update(finished_at=now(), verdict=result.get("verdict"), reasons=result.get("reasons", []),
                  averages=result.get("averages"), reference=result.get("reference"), model=result.get("model"),
                  tokens=result.get("tokens"), seconds=result.get("seconds"),
                  completed=result.get("completed"), queries=result.get("queries"))
    save(a.record, record)


def released(a) -> None:
    record = load(a.record)
    record.update(released=True, release_url=a.release_url, released_at=now())
    save(a.record, record)


def reference(a) -> None:
    """The last RELEASED run that has scores; for the first release, the graded real-mode run."""
    runs = []
    for p in sorted(a.dir.glob("*.json")) if a.dir.exists() else []:
        try:
            r = load(p)
        except json.JSONDecodeError:
            continue
        if r.get("released") and r.get("averages"):
            runs.append((r.get("started_at", ""), p.name, r))
    if runs:
        _, name, r = max(runs)
        ref = {"source": f"last released run: {r['tag']} ({name})", "averages": r["averages"]}
    else:
        g = load(a.fallback)
        ref = {"source": f"graded real-mode run ({a.fallback.as_posix()}, model {g.get('model')})",
               "averages": g["averages"]}
    save(a.out, ref)
    print(json.dumps(ref, indent=2))


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    for k in ("tag", "sha", "image", "digest", "run-url"):
        s.add_argument(f"--{k}", required=True)
    s.add_argument("--dir", type=Path, required=True)
    s.add_argument("--override-reason", default="")
    f = sub.add_parser("finish")
    f.add_argument("--record", type=Path, required=True)
    f.add_argument("--result", type=Path, required=True)
    r = sub.add_parser("released")
    r.add_argument("--record", type=Path, required=True)
    r.add_argument("--release-url", required=True)
    ref = sub.add_parser("reference")
    ref.add_argument("--dir", type=Path, required=True)
    ref.add_argument("--fallback", type=Path, required=True)
    ref.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    if a.cmd == "start":
        print(start(a).as_posix())
    else:
        {"finish": finish, "released": released, "reference": reference}[a.cmd](a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
