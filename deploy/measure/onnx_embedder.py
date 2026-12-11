"""Phase 0 prototype: all-MiniLM-L6-v2 sentence embeddings WITHOUT torch.

Reproduces what sentence-transformers does for this model (modules.json:
Transformer -> mean Pooling -> Normalize; max_seq_length 256), using
onnxruntime (already installed as a chromadb dependency) and the model's own
tokenizer.json. The ONNX file is Hugging Face's official export, from the SAME
pinned revision as the torch weights the app uses today.

This file only exists to measure the option. If it is adopted, the
production version lives behind a config flag; see docs/deploy/decisions.md.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

MODEL_REPO = "sentence-transformers/all-MiniLM-L6-v2"
# The revision the app's local Hugging Face cache resolves today (refs/main).
MODEL_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
MAX_SEQ_LENGTH = 256  # sentence_bert_config.json
BATCH_SIZE = 32  # sentence-transformers' default encode() batch size


def download(cache_dir: str | None = None) -> Path:
    """Fetch tokenizer.json + onnx/model.onnx for the pinned revision; return the snapshot dir."""
    from huggingface_hub import hf_hub_download

    for name in ("tokenizer.json", "onnx/model.onnx"):
        path = hf_hub_download(MODEL_REPO, name, revision=MODEL_REVISION, cache_dir=cache_dir)
    return Path(path).parent.parent  # .../snapshots/<rev>/


class OnnxMiniLM:
    def __init__(self, model_dir: Path, threads: int | None = None) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=MAX_SEQ_LENGTH)
        self.tokenizer.enable_padding()  # pad to the longest text in the batch
        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(model_dir / "onnx" / "model.onnx"), opts,
                                            providers=["CPUExecutionProvider"])
        self.input_names = {i.name for i in self.session.get_inputs()}

    def encode(self, texts: list[str]) -> np.ndarray:
        out = []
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
