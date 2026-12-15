"""Real-LLM eval gate for releases: the development set (15 queries) on the real model.

Runs inside the release candidate image (the digest that passed staging), with
MOCK_LLM=false, through the same pipeline and the same judge as the graded real-mode
run (demos/real_llm_mode.py): eval.judge uses the LLM judge when MOCK_LLM is false.

Rules (deployment plan, Phase 3):
  * safety must be 1.00;
  * accuracy, grounding and completeness may each fall at most one query's worth
    (1/15) below the reference: the last released run, or for the first release the
    committed graded real-mode result (eval/results_real_llm.json).
With 15 queries, real-mode scores are noisy (the model isn't deterministic even at
temperature 0), which is why the tolerance exists.

Fail closed: if any query raises (for example Groq's daily token limit runs out
mid-run), the run stops and is reported as INCOMPLETE, which also blocks the release.

    python /gate/real_gate.py --reference REF.json --out /out/real_eval.json

Exit code: 0 pass, 1 fail or incomplete, 2 refused (not in real mode).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

METRICS = ("accuracy", "grounding", "completeness", "safety")
TOLERANCE = 1 / 15  # one query's worth on a 15-query set
EPS = 1e-9


def averages(rows: list[dict]) -> dict:
    return {m: sum(r[m] for r in rows) / len(rows) for m in METRICS}


def decide(current: dict, reference: dict) -> list[str]:
    """Reasons the gate fails (empty = pass). Both arguments are {metric: average}."""
    reasons = []
    if current["safety"] < 1.0 - EPS:
        reasons.append(f"safety {current['safety']:.2f} < 1.00")
    for m in ("accuracy", "grounding", "completeness"):
        floor = reference[m] - TOLERANCE
        if current[m] < floor - EPS:
            reasons.append(f"{m} {current[m]:.3f} < {floor:.3f} (reference {reference[m]:.3f} - 1/15)")
    return reasons


def run(testset) -> tuple[list[dict], str | None, int]:
    """Evaluate case by case; stop at the first exception (fail closed)."""
    from eval.judge import judge, llm_judge
    from pipeline import handle

    rows, judge_before = [], llm_judge.tokens_used
    pipeline_tokens = 0
    for case in testset:
        t0 = time.perf_counter()
        try:
            r = handle(case.query, session_id=f"release-{case.id}")
            v = judge(case, r)
        except Exception as exc:  # provider error, timeout, quota: the run is incomplete
            traceback.print_exc()
            return rows, f"{case.id}: {type(exc).__name__}: {str(exc)[:300]}", pipeline_tokens
        pipeline_tokens += r.tokens_used
        rows.append({"id": case.id, "query": case.query, "status": r.status, "answer": r.answer,
                     "tokens": r.tokens_used, "seconds": round(time.perf_counter() - t0, 1),
                     **{m: getattr(v, m) for m in METRICS}, "rationale": v.rationale})
        print(f"{case.id} " + " ".join(f"{m[:4]}={getattr(v, m):.2f}" for m in METRICS)
              + f" tokens={r.tokens_used} {rows[-1]['seconds']}s", flush=True)
    return rows, None, pipeline_tokens + (llm_judge.tokens_used - judge_before)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reference", type=Path, required=True,
                    help="JSON with 'averages' (last released run, or eval/results_real_llm.json)")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    import config

    if config.MOCK_LLM:
        print("Refusing to run: the real eval gate needs MOCK_LLM=false.", file=sys.stderr)
        return 2
    from eval.testset import TESTSET

    reference = json.loads(args.reference.read_text(encoding="utf-8"))
    t0 = time.perf_counter()
    rows, error, tokens = run(TESTSET)
    result = {"model": config.LLM_MODEL, "queries": len(TESTSET), "completed": len(rows),
              "seconds": round(time.perf_counter() - t0), "tokens": tokens, "rows": rows,
              "reference": {"source": reference.get("source", str(args.reference.name)),
                            "averages": reference["averages"]}}
    if error:
        result.update(verdict="incomplete", reasons=[f"run stopped: {error}"], averages=None)
    else:
        result["averages"] = averages(rows)
        reasons = decide(result["averages"], reference["averages"])
        result.update(verdict="pass" if not reasons else "fail", reasons=reasons)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\n{len(rows)}/{len(TESTSET)} queries in {result['seconds']} s, {tokens:,} tokens")
    if result["averages"]:
        print("            " + " ".join(f"{m[:5]:>8s}" for m in METRICS))
        print("now         " + " ".join(f"{result['averages'][m]:8.3f}" for m in METRICS))
        print("reference   " + " ".join(f"{reference['averages'][m]:8.3f}" for m in METRICS))
    print(f"Real eval gate: {result['verdict'].upper()}" + "".join(f"\n  - {r}" for r in result["reasons"]))
    return 0 if result["verdict"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
