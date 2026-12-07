"""Deterministic embedding helper shared by index builder and retriever.

Prefers sentence-transformers/all-MiniLM-L6-v2 (normalised). Falls back to a
seeded token-hash embedding (384-d, L2-normalised) so retrieval stays
functional offline. Both paths are deterministic given identical input.
"""
from __future__ import annotations

import hashlib

import numpy as np

DIM = 384
_MODEL = None
_MODEL_NAME = "hash-fallback-384"


def hash_embed(texts: list[str], dim: int = DIM) -> np.ndarray:
    vecs = np.zeros((len(texts), dim), dtype=np.float32)
    for i, t in enumerate(texts):
        for tok in t.lower().split():
            h = int(hashlib.sha256(tok.encode()).hexdigest(), 16)
            vecs[i, h % dim] += 1.0
            vecs[i, (h >> 16) % dim] += 0.5
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (vecs / norms).astype(np.float32)


def _load_model():
    global _MODEL, _MODEL_NAME
    if _MODEL is not None:
        return _MODEL
    from sentence_transformers import SentenceTransformer  # type: ignore
    try:
        import torch  # type: ignore
        torch.use_deterministic_algorithms(True)
    except Exception:
        pass
    _MODEL = SentenceTransformer("all-MiniLM-L6-v2")
    try:
        _MODEL.eval()
    except Exception:
        pass
    _MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
    return _MODEL


def embed(texts: list[str]) -> tuple[np.ndarray, str]:
    """Return (L2-normalised embeddings float32, model_name). Deterministic."""
    try:
        model = _load_model()
        embs = model.encode(texts, show_progress_bar=False, convert_to_numpy=True,
                            normalize_embeddings=True)
        arr = np.asarray(embs, dtype=np.float32)
        name = _MODEL_NAME
    except Exception:
        arr = hash_embed(texts)
        name = "hash-fallback-384"
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (arr / norms).astype(np.float32), name
