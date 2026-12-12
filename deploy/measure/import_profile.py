"""Phase 0: where does the memory go? Resident memory after each startup step.

Runs inside a measurement image (Linux only: reads /proc/self/status).
Each step is cumulative, in the order the app itself loads things, so the
delta column is what that step adds on top of everything before it.

    python -m deploy.measure.import_profile [--nli] [--out profile.json]

--nli also loads the advisory NLI cross-encoder used only in real-LLM mode
(downloads it first if it is not in the image: ~0.7 GB).
"""
from __future__ import annotations

import argparse
import importlib
import json
import time


def rss_mb() -> tuple[float, float]:
    """(current RSS, peak RSS) of this process in MB, from /proc/self/status."""
    fields = {}
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith(("VmRSS:", "VmHWM:")):
                key, value, _unit = line.split()
                fields[key[:-1]] = int(value) / 1024
    return round(fields["VmRSS"], 1), round(fields["VmHWM"], 1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nli", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args()

    rows = []

    def step(name, fn):
        before = rss_mb()[0]
        t0 = time.perf_counter()
        try:
            fn()
        except ModuleNotFoundError as exc:  # e.g. sentence_transformers in the torch-free image
            rows.append({"step": name, "skipped": f"not installed ({exc.name})"})
            print(f"{name:<48} skipped: {exc.name} not installed", flush=True)
            return
        seconds = time.perf_counter() - t0
        now, peak = rss_mb()
        rows.append({"step": name, "seconds": round(seconds, 2), "rss_mb": now,
                     "delta_mb": round(now - before, 1), "peak_mb": peak})
        print(f"{name:<48} {seconds:7.2f}s  rss {now:7.1f} MB  (+{now - before:6.1f})  peak {peak:7.1f} MB",
              flush=True)

    imp = importlib.import_module
    rows.append({"step": "python interpreter", "seconds": 0.0, "rss_mb": rss_mb()[0], "delta_mb": 0.0,
                 "peak_mb": rss_mb()[1]})
    step("import config (telemetry off)", lambda: imp("config"))
    step("import fastapi + pydantic", lambda: (imp("fastapi"), imp("pydantic")))
    step("import chromadb", lambda: imp("chromadb"))
    step("import sentence_transformers (torch)", lambda: imp("sentence_transformers"))
    step("import crewai", lambda: imp("crewai"))
    step("import autogen_agentchat + autogen_ext.openai",
         lambda: (imp("autogen_agentchat"), imp("autogen_ext.models.openai")))
    step("import langchain_core", lambda: imp("langchain_core"))
    step("import api.main (whole app, nothing loaded yet)", lambda: imp("api.main"))

    def load_embedder():
        from rag.index import embed
        embed(["warm-up"])
    step("load embedding model + 1 encode", load_embedder)

    def open_index():
        from rag.chunking import STRATEGIES
        from rag.index import get_collection
        [get_collection(n).count() for n in STRATEGIES]
    step("open Chroma index (both collections)", open_index)

    def one_request():
        from pipeline import handle
        handle("How many days do I get to return a home decor item?", "profile")
    step("one mock pipeline.handle() request", one_request)

    def ten_requests():
        from eval.testset import TESTSET
        from pipeline import handle
        for i, case in enumerate(TESTSET[:10]):
            handle(case.query, f"profile-{i}")
    step("10 more mock requests (distinct sessions)", ten_requests)

    if args.nli:
        def load_nli():
            from guardrails import get_nli
            get_nli().predict([("Nykaa policy: Returns are free.", "Returns cost nothing.")])
        step("load advisory NLI model + 1 prediction (real mode)", load_nli)

    if args.out:
        with open(args.out, "w") as f:
            json.dump(rows, f, indent=2)


if __name__ == "__main__":
    main()
