"""Embed chunks locally and index each strategy in its own ChromaDB collection.

Run:  python -m rag.index      (rebuilds both collections)
"""
from __future__ import annotations

import threading
from functools import lru_cache

import config
import chromadb
from chromadb.config import Settings

from rag.cache import answer_cache
from rag.chunking import STRATEGIES, chunk_corpus, chunk_document


_EMBEDDER_LOCK = threading.Lock()


def get_embedder():
    """The embedding model, loaded once. The lock matters in the deployed service: a
    startup warm-up thread and the first request could otherwise both load a copy
    (~150 MB extra on a 512 MB host)."""
    with _EMBEDDER_LOCK:
        return _load_embedder()


@lru_cache(maxsize=1)
def _load_embedder():
    """Load the embedding model from the local cache; download it only on first use.

    sentence_transformers is imported here, not at module top, so that the
    deployed image (EMBEDDING_BACKEND=onnx) never needs torch installed."""
    if config.EMBEDDING_BACKEND == "onnx":
        from rag.onnx_embedder import OnnxEmbedder

        return OnnxEmbedder.load()
    from sentence_transformers import SentenceTransformer

    try:
        return SentenceTransformer(config.EMBED_MODEL, local_files_only=True)
    except OSError:
        print(f"[index] {config.EMBED_MODEL} not cached yet - downloading once (~90 MB)...")
        return SentenceTransformer(config.EMBED_MODEL)


get_embedder.cache_clear = _load_embedder.cache_clear  # keep the lru_cache API for tests


def embed(texts: list[str]) -> list[list[float]]:
    return get_embedder().encode(texts, normalize_embeddings=True).tolist()


_CLIENT_LOCK = threading.Lock()


def get_client() -> chromadb.ClientAPI:
    """The persistent Chroma client, created once even when several threads ask at
    the same moment (the deployed service's startup warm-up and health checks)."""
    with _CLIENT_LOCK:
        return _open_client()


@lru_cache(maxsize=1)
def _open_client() -> chromadb.ClientAPI:
    return chromadb.PersistentClient(
        path=str(config.CHROMA_DIR), settings=Settings(anonymized_telemetry=False)
    )


get_client.cache_clear = _open_client.cache_clear  # keep the lru_cache API


# HNSW is approximate and its graph is built with randomness, so with the default
# search breadth a freshly built index can occasionally miss a low-similarity
# neighbour (seen once in a fresh-clone test). With ~50 chunks per collection,
# ef >= collection size makes search effectively exhaustive: exact and identical
# on every machine.
HNSW_SETTINGS = {"hnsw:space": "cosine", "hnsw:search_ef": 100, "hnsw:construction_ef": 200}


def get_collection(name: str):
    return get_client().get_or_create_collection(name=name, metadata=HNSW_SETTINGS)


def _embedding_text(chunk: dict) -> str:
    """Contextual chunk header: the parent document's title is embedded with the
    chunk (stored text stays the raw chunk). Short policy sentences rarely repeat
    their topic, e.g. 'Nykaa currently delivers only to addresses within India'
    never says 'shipping' - its title does."""
    return f"{chunk['metadata']['title']}: {chunk['text']}"


def _upsert(collection, chunks: list[dict]) -> None:
    collection.upsert(
        ids=[c["id"] for c in chunks],
        embeddings=embed([_embedding_text(c) for c in chunks]),
        documents=[c["text"] for c in chunks],
        metadatas=[c["metadata"] for c in chunks],
    )


def build_index() -> dict[str, int]:
    """(Re)index the whole KB into both collections. Returns chunk counts."""
    counts = {}
    for name in STRATEGIES:
        collection = get_collection(name)
        chunks = chunk_corpus(name)
        stale = set(collection.get(include=[])["ids"]) - {c["id"] for c in chunks}
        if stale:
            collection.delete(ids=sorted(stale))
        _upsert(collection, chunks)
        counts[name] = collection.count()
    answer_cache.clear()
    return counts


def upsert_document(doc: dict) -> dict[str, int]:
    """Add or update a single document in both collections (used by /add-document)."""
    added = {}
    for name in STRATEGIES:
        collection = get_collection(name)
        old = collection.get(where={"doc_id": doc["doc_id"]}, include=[])["ids"]
        if old:
            collection.delete(ids=old)
        chunks = chunk_document(doc, name)
        _upsert(collection, chunks)
        added[name] = len(chunks)
    answer_cache.clear()  # cached answers (incl. "I don't know") may now be stale
    return added


def parent_chunks(doc_id: str, collection: str) -> list[str]:
    """All chunks of one document in its original order (small-to-big expansion)."""
    got = get_collection(collection).get(where={"doc_id": doc_id}, include=["documents", "metadatas"])
    pairs = sorted(zip(got["metadatas"], got["documents"]), key=lambda p: p[0]["chunk_index"])
    return [text for _, text in pairs]


def ensure_index() -> None:
    if any(get_collection(name).count() == 0 for name in STRATEGIES):
        build_index()


def search(query: str, collection: str, k: int = config.TOP_K) -> list[dict]:
    """Top-k chunks with cosine similarity (1 - cosine distance), best first."""
    ensure_index()
    res = get_collection(collection).query(
        query_embeddings=embed([query]), n_results=k, include=["documents", "metadatas", "distances"]
    )
    return [
        {
            "id": cid,
            "text": text,
            "doc_id": meta["doc_id"],
            "title": meta["title"],
            "similarity": round(1.0 - dist, 4),
        }
        for cid, text, meta, dist in zip(
            res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]
        )
    ]


if __name__ == "__main__":
    print(build_index())
