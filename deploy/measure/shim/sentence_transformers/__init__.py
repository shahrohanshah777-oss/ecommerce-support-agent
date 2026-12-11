"""MEASUREMENT-ONLY stand-in for the `sentence_transformers` package.

Used only by deploy/measure/Dockerfile.onnx to measure the footprint of a
torch-free image without editing application code. It implements the two
calls the app makes: SentenceTransformer(name, local_files_only=...) and
.encode(texts, normalize_embeddings=True). CrossEncoder (the advisory NLI
model, real-LLM mode only) is deliberately unavailable in this image.
"""
from __future__ import annotations

from deploy.measure.onnx_embedder import MODEL_REPO, OnnxMiniLM, download


class SentenceTransformer:
    def __init__(self, name: str, local_files_only: bool = False, **_: object) -> None:
        if name != MODEL_REPO:
            raise ValueError(f"measurement shim only supports {MODEL_REPO}, not {name}")
        self._model = OnnxMiniLM(download())  # hf_hub_download reuses the baked cache

    def encode(self, texts, normalize_embeddings: bool = True, **_: object):
        if not normalize_embeddings:
            raise ValueError("the app always normalises embeddings")
        return self._model.encode(list(texts))


class CrossEncoder:
    def __init__(self, *_: object, **__: object) -> None:
        raise RuntimeError("NLI model not available in the torch-free measurement image")
