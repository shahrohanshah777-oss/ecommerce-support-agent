"""The release eval ledger: one JSON record per release attempt, on the eval-history branch.

Records live in deploy/eval_gate/history/ on a separate branch, eval-history, because main
accepts changes only through pull requests and a release must record its own result. The
branch is append-only by convention: the release workflow adds and updates its own
record; nothing else writes there. It is also the source for the release history page.

    history.py start     --dir D --tag vX.Y.Z --sha S --image I --digest sha256:... --run-url U
                         [--override-reason TEXT]        -> prints the new record's path
    history.py open      (same as start, without --override-reason) --resume-out R.json --reference R2.json
                         -> resumes this tag's unfinished (partial) attempt on the same digest,
                            else starts a new one; prints the record's path
    history.py due       --dir D        -> the tag whose unfinished attempt may run its next batch now
    history.py finish    --record P --result real_eval.json
    history.py released  --record P --release-url U
    history.py reference --dir D --fallback eval/results_real_llm.json --out REF.json

`open` is called BEFORE each eval batch begins and stamps last_batch_at, so a batch that
crashes still counts against the one-batch-a-day rule (quota_check.py reads it). An
attempt whose batches haven't covered all 15 queries yet has verdict "partial"; the next
batch resumes it, on the same image digest only, within RESUME_DAYS. Standard library only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

RESUME_DAYS = 7  # an unfinished attempt older than this is abandoned; a new one starts over


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save(path: Path, record: dict) -> None:
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def start(a) -> Path:
    a.dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path, n = a.dir / f"{stamp}_{a.tag}.json", 1
    while path.exists():  # never overwrite another attempt's record
        n += 1
        path = a.dir / f"{stamp}_{a.tag}_{n}.json"
    override = (a.override_reason or "").strip() or None
    save(path, {"tag": a.tag, "git_sha": a.sha, "image": a.image, "digest": a.digest, "run_url": a.run_url,
                "started_at": now(), "finished_at": None, "real_eval_attempted": override is None,
                "override_reason": override, "verdict": "overridden" if override else "running",
                "reasons": [], "averages": None, "reference": None, "model": None, "tokens": None,
                "seconds": None, "released": False, "release_url": None})
    return path


def resumable(directory: Path, tag: str, digest: str, at: dt.datetime) -> Path | None:
    """This tag's unfinished attempt on the same digest, started within RESUME_DAYS."""
    found = []
    for p in sorted(directory.glob("*.json")) if directory.exists() else []:
        try:
            r = load(p)
            started = dt.datetime.fromisoformat(r["started_at"])
        except (json.JSONDecodeError, KeyError, ValueError):
            continue
        if r.get("tag") == tag and r.get("digest") == digest and r.get("verdict") == "partial" \
                and at - started < dt.timedelta(days=RESUME_DAYS):
            found.append((r["started_at"], p))
    return max(found)[1] if found else None


def due(directory: Path, at: dt.datetime) -> str | None:
    """The tag of the newest unfinished attempt whose last batch started 24 h or more ago."""
    found = []
    for p in sorted(directory.glob("*.json")) if directory.exists() else []:
        try:
            r = load(p)
            started = dt.datetime.fromisoformat(r["started_at"])
            last = dt.datetime.fromisoformat(r.get("last_batch_at") or r["started_at"])
        except (json.JSONDecodeError, KeyError, ValueError):
            continue
        if r.get("verdict") == "partial" and at - started < dt.timedelta(days=RESUME_DAYS) \
                and at - last >= dt.timedelta(hours=24):
            found.append((r["started_at"], r["tag"]))
    return max(found)[1] if found else None


def open_attempt(a) -> Path:
    """Resume the unfinished attempt for this tag and digest, or start a new one.

    Writes --resume-out (earlier batches' rows, tokens, seconds; empty for a new attempt)
    and, when resuming, overwrites --reference with the reference the attempt began with,
    so every batch of one attempt is judged against the same scores."""
    path = resumable(a.dir, a.tag, a.digest, dt.datetime.now(dt.timezone.utc))
    if path is None:
        a.override_reason = ""
        path = start(a)
        record = load(path)
        save(a.resume_out, {})
    else:
        record = load(path)
        save(a.resume_out, {"rows": record.get("rows", []), "tokens": record.get("tokens") or 0,
                            "seconds": record.get("seconds") or 0, "batches": len(record.get("batches", []))})
        if record.get("reference"):
            save(a.reference, record["reference"])
    record.update(last_batch_at=now(), verdict="running", run_url=a.run_url)
    save(path, record)
    return path


def finish(a) -> None:
    record = load(a.record)
    result = load(a.result) if a.result.exists() else {"verdict": "incomplete",
                                                       "reasons": ["the eval produced no result file"]}
    batch = dict(result.get("batch") or {}, started_at=record.get("last_batch_at"), finished_at=now(),
                 run_url=record.get("run_url"))
    record.update(finished_at=None if result.get("verdict") == "partial" else now(),
                  verdict=result.get("verdict"), reasons=result.get("reasons", []),
                  averages=result.get("averages"), reference=result.get("reference") or record.get("reference"),
                  model=result.get("model"),
                  tokens=result.get("tokens", record.get("tokens")), seconds=result.get("seconds", record.get("seconds")),
                  completed=result.get("completed", record.get("completed")), queries=result.get("queries"),
                  rows=result.get("rows", record.get("rows", [])),
                  batches=record.get("batches", []) + [batch])
    save(a.record, record)


def released(a) -> None:
    record = load(a.record)
    record.update(released=True, release_url=a.release_url, released_at=now())
    save(a.record, record)


def reference(a) -> None:
    """The last RELEASED run that has scores; for the first release, the committed real-mode run."""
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
        ref = {"source": f"committed real-mode run ({a.fallback.as_posix()}, model {g.get('model')})",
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
    o = sub.add_parser("open")
    for k in ("tag", "sha", "image", "digest", "run-url"):
        o.add_argument(f"--{k}", required=True)
    o.add_argument("--dir", type=Path, required=True)
    o.add_argument("--resume-out", type=Path, required=True)
    o.add_argument("--reference", type=Path, required=True)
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
    d = sub.add_parser("due")
    d.add_argument("--dir", type=Path, required=True)
    a = ap.parse_args()
    if a.cmd == "start":
        print(start(a).as_posix())
    elif a.cmd == "open":
        print(open_attempt(a).as_posix())
    elif a.cmd == "due":
        print(due(a.dir, dt.datetime.now(dt.timezone.utc)) or "")
    else:
        {"finish": finish, "released": released, "reference": reference}[a.cmd](a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
