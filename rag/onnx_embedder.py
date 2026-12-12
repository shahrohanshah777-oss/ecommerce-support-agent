"""all-MiniLM-L6-v2 sentence embeddings on onnxruntime, without torch.

Selected with EMBEDDING_BACKEND=onnx (the deployed image); the default stays
sentence-transformers. It reproduces what sentence-transformers does for this
model (modules.json: Transformer -> mean Pooling -> Normalize; max_seq_length
256) using Hugging Face's official ONNX export and the model's own
tokenizer.json, both from the pinned revision config.EMBED_MODEL_REVISION.
onnxruntime and tokenizers are already installed as chromadb dependencies.

Equivalence with the torch model (identical retrieval and generation on every
demo and eval query): docs/deploy/measurements/baseline.md.

    python -m rag.onnx_embedder --download   # fetch the two files (image build time)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np

import config

MAX_SEQ_LENGTH = 256  # sentence_bert_config.json
BATCH_SIZE = 32  # sentence-transformers' default encode() batch size
FILES = ("tokenizer.json", "onnx/model.onnx")


def snapshot_dir() -> Path:
    """Where the Hugging Face cache keeps the pinned revision (no network needed)."""
    hf_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
    repo = "models--" + config.EMBED_MODEL.replace("/", "--")
    return hf_home / "hub" / repo / "snapshots" / config.EMBED_MODEL_REVISION


def download() -> Path:
    from huggingface_hub import hf_hub_download

    for name in FILES:
        hf_hub_download(config.EMBED_MODEL, name, revision=config.EMBED_MODEL_REVISION)
    return snapshot_dir()


class OnnxEmbedder:
    """Drop-in for the one SentenceTransformer method the app uses: encode()."""

    def __init__(self, model_dir: Path, threads: int | None = None, mem_arena: bool = True) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=MAX_SEQ_LENGTH)
        self.tokenizer.enable_padding()  # pad to the longest text in each batch
        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
        opts.enable_cpu_mem_arena = mem_arena
        self.session = ort.InferenceSession(str(model_dir / "onnx" / "model.onnx"), opts,
                                            providers=["CPUExecutionProvider"])
        self.input_names = {i.name for i in self.session.get_inputs()}

    @classmethod
    def load(cls) -> "OnnxEmbedder":
        """From the local cache; downloads once if missing (dev only: the image bakes it in).

        ONNX_THREADS / ONNX_MEM_ARENA tune onnxruntime for small hosts (0.1 CPU,
        512 MB); unset keeps onnxruntime's defaults."""
        path = snapshot_dir()
        if not all((path / f).exists() for f in FILES):
            print(f"[onnx] {config.EMBED_MODEL}@{config.EMBED_MODEL_REVISION[:7]} not cached yet - downloading once...")
            path = download()
        threads = int(os.environ["ONNX_THREADS"]) if os.environ.get("ONNX_THREADS") else None
        arena = os.environ.get("ONNX_MEM_ARENA", "true").strip().lower() == "true"
        return cls(path, threads=threads, mem_arena=arena)

    def encode(self, texts, normalize_embeddings: bool = True, **_: object) -> np.ndarray:
        if not normalize_embeddings:
            raise ValueError("the app always uses normalised embeddings")
        texts, out = list(texts), []
        for start in range(0, len(texts), BATCH_SIZE):
            enc = self.tokenizer.encode_batch(texts[start:start + BATCH_SIZE])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            feeds = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self.input_names:
                feeds["token_type_ids"] = np.array([e.type_ids for e in enc], dtype=np.int64)
            hidden = self.session.run(None, feeds)[0]  # (batch, seq, 384) token embeddings
            m = mask[..., None].astype(np.float32)
            pooled = (hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)  # mean pooling
            out.append(pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12, None))
        return np.vstack(out) if out else np.zeros((0, 384), dtype=np.float32)


if __name__ == "__main__":
    if "--download" in sys.argv:
        print(download())
