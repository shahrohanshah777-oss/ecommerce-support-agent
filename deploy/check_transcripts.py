"""Are the regenerated transcripts and eval results identical to the committed ones?

`python run_all_demos.py` rewrites transcripts/ and eval/results_*.json. A few
things in them differ on every run by design (README, "Reproducibility check"),
so they are masked before comparing; everything else must match byte for byte:

  * the "# Generated: <timestamp>" header line of every transcript;
  * random trace IDs (hex, 12+ characters) and the demo server's loopback port;
  * wall-clock timings ("52.9 ms", latency_ms=..., "@timestamp"), including the
    padding a fixed-width timing gets when its number of digits changes;
  * the path separator in "Saved eval\\results_....json": the committed
    transcripts were generated on Windows, CI runs on Linux.

    python deploy/check_transcripts.py [--ref HEAD]

Exit code 1, with a diff, if anything else changed or a file appeared/disappeared.
"""
from __future__ import annotations

import argparse
import difflib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRACKED = ("transcripts", "eval")
MASKS = [
    (re.compile(r"^# Generated: .*$", re.M), "# Generated: <time>"),
    (re.compile(r"\b[0-9a-f]{12,32}\b"), "<hex-id>"),
    (re.compile(r"127\.0\.0\.1:\d+"), "127.0.0.1:<port>"),
    (re.compile(r" *\d+(?:\.\d+)? *ms\b"), " <n> ms"),
    (re.compile(r"\b(eval|transcripts|logs)\\(?=\S)"), r"\1/"),
    (re.compile(r"(latency_ms[\"']?\s*[=:]\s*)\d+(?:\.\d+)?"), r"\1<n>"),
    (re.compile(r"(\"@timestamp\":\s*)\"[^\"]*\""), r"\1<time>"),
]


def normalise(text: str) -> str:
    for pattern, repl in MASKS:
        text = pattern.sub(repl, text)
    return text


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", default="HEAD")
    args = ap.parse_args()

    committed = [p for p in git("ls-tree", "-r", "--name-only", args.ref, "--", *TRACKED).splitlines()
                 if p.startswith("transcripts/") or (p.startswith("eval/results") and p.endswith(".json"))]
    present = {str(p.relative_to(ROOT)).replace("\\", "/") for d in TRACKED for p in (ROOT / d).rglob("*")
               if p.is_file() and (d == "transcripts" or (p.name.startswith("results") and p.suffix == ".json"))}
    problems = []
    for path in sorted(set(committed) | present):
        if path not in present:
            problems.append(f"missing: {path}")
            continue
        if path not in committed:
            problems.append(f"new file: {path}")
            continue
        old = normalise(git("show", f"{args.ref}:{path}"))
        new = normalise((ROOT / path).read_text(encoding="utf-8"))
        if old.replace("\r\n", "\n") != new.replace("\r\n", "\n"):
            diff = difflib.unified_diff(old.splitlines(), new.splitlines(), f"{args.ref}:{path}", path, lineterm="", n=1)
            problems.append("changed: " + path + "\n" + "\n".join(list(diff)[:40]))
    for p in problems:
        print(p)
    print(f"{len(committed)} committed files compared; {'IDENTICAL' if not problems else f'{len(problems)} problem(s)'} "
          "(masking only generation time, trace IDs, ports and timings)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
