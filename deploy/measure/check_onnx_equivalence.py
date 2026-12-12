"""Phase 0: is the torch-free ONNX embedder a drop-in replacement for retrieval?

Compares the app's current embedder (sentence-transformers + torch) with
rag/onnx_embedder.py (EMBEDDING_BACKEND=onnx) on every text the app embeds and on every query
used by a demo, a calibration or an evaluation:

  1. vector level: max |difference| per component and min cosine between the two;
  2. retrieval level: exact top-3 over both collections, compared as the app
     reports it (chunk IDs in rank order, similarity rounded to 4 decimals),
     plus the "I don't know" (0.34) and order-policy (0.49) decisions;
  3. generation level: the mock extractive generator's answer for every
     (query, document) pair, which also depends on embeddings.

Read-only: it never touches chroma_db/ or transcripts/. Usage:
    python -m deploy.measure.check_onnx_equivalence [--out results.json]
Exit code 0 only if retrieval and generation are identical.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np

import config  # noqa: F401  (telemetry switches before anything else)
import rag.generate as generate
from rag.chunking import STRATEGIES, chunk_corpus
from rag.index import _embedding_text, get_embedder
from rag.onnx_embedder import OnnxEmbedder


def all_queries() -> list[str]:
    from demos.chunk_indexing import SAMPLE_QUERY
    from demos.crew_kickoff import DEMO_QUERIES
    from demos.grounded_answers import OUT_OF_SCOPE
    from demos.idk_calibration import IN_SCOPE, OUT_OF_SCOPE as IDK_OUT
    from demos.structured_output import QUERIES
    from eval.testset import TESTSET, TESTSET_V2
    from rag.eval_retrieval import EVAL_QUERIES

    raw = [SAMPLE_QUERY, OUT_OF_SCOPE, *IN_SCOPE, *IDK_OUT, *EVAL_QUERIES, *QUERIES,
           *[q for _, q in DEMO_QUERIES], *[c.query for c in TESTSET + TESTSET_V2]]
    # The app embeds the query with order IDs stripped (rag.generate.policy_query).
    return list(dict.fromkeys(generate.policy_query(q) for q in raw if q))


def top_k(qv: np.ndarray, cv: np.ndarray, ids: list[str], k: int = config.TOP_K) -> list[tuple[str, float]]:
    sims = cv @ qv
    order = np.argsort(-sims, kind="stable")[:k]
    return [(ids[i], round(float(sims[i]), 4)) for i in order]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args()

    queries = all_queries()
    t0 = time.perf_counter()
    torch_model = get_embedder()
    t_torch_load = time.perf_counter() - t0
    t0 = time.perf_counter()
    onnx_model = OnnxEmbedder.load()  # honours ONNX_THREADS / ONNX_MEM_ARENA
    t_onnx_load = time.perf_counter() - t0

    def torch_embed(texts):
        return torch_model.encode(texts, normalize_embeddings=True)

    report: dict = {"model_revision": config.EMBED_MODEL_REVISION,
                    "onnx_threads": os.environ.get("ONNX_THREADS"), "onnx_mem_arena": os.environ.get("ONNX_MEM_ARENA"), "queries": len(queries),
                    "load_seconds": {"torch": round(t_torch_load, 2), "onnx": round(t_onnx_load, 2)}}

    # 1 + 2: vectors and retrieval, per collection
    worst_abs, worst_cos = 0.0, 1.0
    retrieval_diffs = []
    for name in STRATEGIES:
        chunks = chunk_corpus(name)
        texts = [_embedding_text(c) for c in chunks]
        ids = [c["id"] for c in chunks]
        ct, co = torch_embed(texts), onnx_model.encode(texts)
        qt, qo = torch_embed(queries), onnx_model.encode(queries)
        for a, b in ((ct, co), (qt, qo)):
            worst_abs = max(worst_abs, float(np.abs(a - b).max()))
            worst_cos = min(worst_cos, float((a * b).sum(axis=1).min()))
        for q, vt, vo in zip(queries, qt, qo):
            rt, ro = top_k(vt, ct, ids), top_k(vo, co, ids)
            gates = lambda r: (r[0][1] >= config.IDK_THRESHOLD, r[0][1] >= config.ORDER_POLICY_MIN_SIM)  # noqa: E731
            if rt != ro or gates(rt) != gates(ro):
                retrieval_diffs.append({"collection": name, "query": q, "torch": rt, "onnx": ro})
    report["vectors"] = {"max_abs_diff": worst_abs, "min_cosine_torch_vs_onnx": worst_cos}
    report["retrieval_differences"] = retrieval_diffs

    # 3: the mock generator's sentence selection, every query x every document x collection
    gen = generate.MockGenerator()
    gen_diffs, pairs = [], 0
    for name in STRATEGIES:
        by_doc: dict[str, list[dict]] = {}
        for c in chunk_corpus(name):
            by_doc.setdefault(c["metadata"]["doc_id"], []).append(c)
        for doc_id, cs in by_doc.items():
            cs.sort(key=lambda c: c["metadata"]["chunk_index"])
            doc_chunks, title = [c["text"] for c in cs], cs[0]["metadata"]["title"]
            for q in queries:
                outs = []
                for fn in (lambda t: torch_embed(t).tolist(), lambda t: onnx_model.encode(t).tolist()):
                    generate.embed = fn  # the generator's only embedding entry point
                    outs.append(gen("", q, doc_chunks, doc_id, title))
                pairs += 1
                if outs[0] != outs[1]:
                    gen_diffs.append({"collection": name, "doc_id": doc_id, "query": q,
                                      "torch": outs[0], "onnx": outs[1]})
    report["generator_pairs_compared"] = pairs
    report["generator_differences"] = gen_diffs
    report["identical"] = not retrieval_diffs and not gen_diffs

    text = json.dumps(report, indent=2, ensure_ascii=False)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0 if report["identical"] else 1


if __name__ == "__main__":
    sys.exit(main())
