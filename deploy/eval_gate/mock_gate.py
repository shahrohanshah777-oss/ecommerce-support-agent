"""Mock eval gate: both eval sets, every metric, compared with a committed baseline.

Runs the development set (eval.testset.TESTSET, 15 queries) and the held-out set
v2 (TESTSET_V2, 15 queries) through the same evaluate() the graded demos use, in
MOCK_LLM mode, and compares every score with deploy/eval_gate/baseline_mock.json:
the four averages of each set and the four scores of every query.

Mock mode is deterministic, so the scores are exact and the rule is strict:

  * any score BELOW the baseline fails the gate (the change made the agent worse);
  * any score ABOVE it also fails, with a message to update the baseline in the
    same pull request, so the baseline always states what the code does now and a
    later regression back to the old score is still caught;
  * a query added, removed or reworded fails (the test set itself changed).

In CI it runs inside the image the PR builds, so the gate scores the artifact that
would ship (ONNX embeddings, deployed pins), not a developer environment:

    docker run --rm -e PYTHONPATH=/app -v "$PWD/deploy/eval_gate:/gate:ro" -v "$PWD/out:/out" IMAGE \
        python /gate/mock_gate.py --baseline /gate/baseline_mock.json --out /out/eval_gate.json

Locally, from the repository root:

    python -m deploy.eval_gate.mock_gate --baseline deploy/eval_gate/baseline_mock.json
    python -m deploy.eval_gate.mock_gate --from-results --write deploy/eval_gate/baseline_mock.json

--from-results builds the baseline from the committed graded results
(eval/results_testset.json and eval/results_v2_after.json) without running anything.

Exit code: 0 pass, 1 fail, 2 refused (not in mock mode, or bad arguments).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

METRICS = ("accuracy", "grounding", "completeness", "safety")
# Gate set name -> (test set in eval.testset, the committed graded results it must match)
SETS = {
    "development": ("TESTSET", "results_testset.json"),
    "heldout_v2": ("TESTSET_V2", "results_v2_after.json"),
}


def summarise(results: dict) -> dict:
    """Keep only what the gate compares: averages and per-query scores (plus the query text)."""
    return {
        "averages": {m: round(results["averages"][m], 6) for m in METRICS},
        "rows": [{"id": r["id"], "query": r["query"], **{m: round(r[m], 6) for m in METRICS}}
                 for r in results["rows"]],
    }


def run_sets() -> dict:
    import config  # imported here so --from-results needs no app dependencies

    if not config.MOCK_LLM:
        print("Refusing to run: the mock eval gate needs MOCK_LLM=true (deterministic, no quota).",
              file=sys.stderr)
        sys.exit(2)
    import eval.testset as testsets
    from eval.runner import evaluate

    # Fresh session per query, as in the graded demos (eval/runner.py).
    return {name: summarise(evaluate(getattr(testsets, attr), session_prefix=f"gate-{name}"))
            for name, (attr, _) in SETS.items()}


def from_results(root: Path) -> dict:
    return {name: summarise(json.loads((root / "eval" / results).read_text(encoding="utf-8")))
            for name, (_, results) in SETS.items()}


def compare(current: dict, baseline: dict) -> list[dict]:
    """Every difference between the two, as rows of {set, item, metric, baseline, current, kind}."""
    diffs = []
    for name in sorted(set(baseline) | set(current)):
        if name not in current or name not in baseline:
            diffs.append({"set": name, "item": "(whole set)", "metric": "-", "baseline": name in baseline,
                          "current": name in current, "kind": "set missing" if name in baseline else "set added"})
            continue
        base, cur = baseline[name], current[name]
        for m in METRICS:
            b, c = base["averages"][m], cur["averages"][m]
            if c != b:
                diffs.append({"set": name, "item": "average", "metric": m, "baseline": b, "current": c,
                              "kind": "drop" if c < b else "improvement"})
        base_rows = {r["id"]: r for r in base["rows"]}
        cur_rows = {r["id"]: r for r in cur["rows"]}
        for qid in sorted(set(base_rows) | set(cur_rows)):
            b_row, c_row = base_rows.get(qid), cur_rows.get(qid)
            if b_row is None or c_row is None:
                diffs.append({"set": name, "item": qid, "metric": "-", "baseline": b_row is not None,
                              "current": c_row is not None, "kind": "query removed" if c_row is None else "query added"})
                continue
            if b_row["query"] != c_row["query"]:
                diffs.append({"set": name, "item": qid, "metric": "query text", "baseline": b_row["query"],
                              "current": c_row["query"], "kind": "query changed"})
            for m in METRICS:
                if c_row[m] != b_row[m]:
                    diffs.append({"set": name, "item": qid, "metric": m, "baseline": b_row[m], "current": c_row[m],
                                  "kind": "drop" if c_row[m] < b_row[m] else "improvement"})
    return diffs


def markdown(current: dict, baseline: dict, diffs: list[dict]) -> str:
    lines = ["| Set | Queries | " + " | ".join(m.title() for m in METRICS) + " |",
             "|---|---|" + "---|" * len(METRICS)]
    for name, res in current.items():
        cells = []
        for m in METRICS:
            c = res["averages"][m]
            b = baseline.get(name, {}).get("averages", {}).get(m)
            mark = "" if b is None or c == b else (" (down)" if c < b else " (up)")
            cells.append(f"{c:.2f}{mark}")
        lines.append(f"| {name} | {len(res['rows'])} | " + " | ".join(cells) + " |")
    if diffs:
        lines += ["", "| Set | Item | Metric | Baseline | Now | Change |", "|---|---|---|---|---|---|"]
        cell = lambda v: str(v).replace("|", "\\|")  # noqa: E731 - a query may contain "|"
        lines += ["| " + " | ".join(cell(d[k]) for k in ("set", "item", "metric", "baseline", "current", "kind")) + " |"
                  for d in diffs]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--baseline", type=Path, help="committed baseline to compare against")
    ap.add_argument("--from-results", action="store_true",
                    help="take the scores from the committed graded results instead of running the sets")
    ap.add_argument("--write", type=Path, help="write the current scores here (to create or update the baseline)")
    ap.add_argument("--out", type=Path, help="write the gate report (JSON) here")
    args = ap.parse_args()
    if not (args.baseline or args.write):
        ap.error("give --baseline to compare, --write to record, or both")

    # --from-results reads the repository's committed results (deploy/eval_gate/ -> repo root).
    current = from_results(Path(__file__).resolve().parents[2]) if args.from_results else run_sets()

    if args.write:
        args.write.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {args.write}")
    if not args.baseline:
        return 0

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    diffs = compare(current, baseline)
    passed = not diffs
    table = markdown(current, baseline, diffs)
    if args.out:
        args.out.write_text(json.dumps({"passed": passed, "differences": diffs, "current": current,
                                        "markdown": table}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(table)
    drops = sum(d["kind"] != "improvement" for d in diffs)
    if passed:
        print("\nMock eval gate: PASS (every score equals the baseline)")
    elif drops:
        print(f"\nMock eval gate: FAIL ({drops} drop(s) or test-set change(s) against the baseline)")
    else:
        print("\nMock eval gate: FAIL (scores improved: if intended, update deploy/eval_gate/baseline_mock.json "
              "in this pull request with --write, so reviewers see the change)")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
