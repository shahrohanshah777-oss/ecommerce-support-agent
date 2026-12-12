"""MEASUREMENT-ONLY stand-in for the `sentence_transformers` package.

Used only by deploy/measure/Dockerfile.onnx (Phase 0) to measure the footprint of a
torch-free image without editing application code. It implements the two
calls the app makes: SentenceTransformer(name, local_files_only=...) and
.encode(texts, normalize_embeddings=True). CrossEncoder (the advisory NLI
model, real-LLM mode only) is deliberately unavailable in this image.
"""
from __future__ import annotations

import config
from rag.onnx_embedder import OnnxEmbedder


class SentenceTransformer:
    def __init__(self, name: str, local_files_only: bool = False, **_: object) -> None:
        if name != config.EMBED_MODEL:
            raise ValueError(f"measurement shim only supports {config.EMBED_MODEL}, not {name}")
        self._model = OnnxEmbedder.load()

    def encode(self, texts, normalize_embeddings: bool = True, **_: object):
        if not normalize_embeddings:
            raise ValueError("the app always normalises embeddings")
        return self._model.encode(texts)


class CrossEncoder:
    def __init__(self, *_: object, **__: object) -> None:
        raise RuntimeError("NLI model not available in the torch-free measurement image")
