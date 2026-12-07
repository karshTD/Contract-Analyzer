"""Build 4 isolated RAG databases: exact FAISS IndexFlatIP + SQLite FTS5.

Reads:  data/shards/<domain>/shard_*.jsonl
Writes per domain under data/multi_rag/<domain>/:
    faiss.index     — IndexFlatIP over L2-normalised embeddings (exact search)
    metadata.db     — SQLite with FTS5 (doc_id, text, metadata_json, fields)
    manifest.json   — doc count, dim, model, created_at

Deterministic: fixed seeds, doc_id-sorted order, no approximate index.
Embeddings: sentence-transformers (all-MiniLM-L6-v2) when importable,
else a seeded hash-based fallback (384-d, L2-normalised).

Usage:
    python pipeline/build_indexes.py
    python pipeline/build_indexes.py --domain rbi_guidelines
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sqlite3

import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARD_ROOT = os.path.join(BASE_DIR, "data", "shards")
RAG_ROOT = os.path.join(BASE_DIR, "data", "multi_rag")
DOMAINS = ("rbi_guidelines", "consumer_laws", "data_protection_laws", "bank_tnc_corpus")
DIM = 384


def load_shards(domain: str) -> list[dict]:
    pattern = os.path.join(SHARD_ROOT, domain, "shard_*.jsonl")
    docs: list[dict] = []
    for path in sorted(glob.glob(pattern)):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    docs.append(json.loads(line))
    docs.sort(key=lambda d: d["doc_id"])  # deterministic tie-break order
    return docs


def hash_embed(texts: list[str], dim: int = DIM) -> np.ndarray:
    """Deterministic fallback embedding: token-hash averaging, L2-normalised."""
    vecs = np.zeros((len(texts), dim), dtype=np.float32)
    for i, t in enumerate(texts):
        for tok in t.lower().split():
            h = int(hashlib.sha256(tok.encode()).hexdigest(), 16)
            vecs[i, h % dim] += 1.0
            vecs[i, (h >> 16) % dim] += 0.5
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (vecs / norms).astype(np.float32)


def get_embeddings(texts: list[str]) -> tuple[np.ndarray, str]:
    try:
        from sentence_transformers import SentenceTransformer  # type: ignore
        import torch  # type: ignore
        try:
            torch.use_deterministic_algorithms(True)
        except Exception:
            pass
        model = SentenceTransformer("all-MiniLM-L6-v2")
        model.eval()
        embs = model.encode(texts, show_progress_bar=False, convert_to_numpy=True,
                            normalize_embeddings=True)
        return np.asarray(embs, dtype=np.float32), "sentence-transformers/all-MiniLM-L6-v2"
    except Exception as e:
        print(f"[Build] sentence-transformers unavailable ({e}); using hash fallback.")
        return hash_embed(texts), "hash-fallback-384"


def build_domain(domain: str) -> dict:
    import faiss  # local import so error is clear per domain
    docs = load_shards(domain)
    if not docs:
        print(f"[Build] {domain}: no shards found — skipping.")
        return {"domain": domain, "docs": 0}
    texts = [d["text"] for d in docs]
    embs, model_name = get_embeddings(texts)
    dim = embs.shape[1]
    norms = np.linalg.norm(embs, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    embs = (embs / norms).astype(np.float32)  # cosine via inner product

    index = faiss.IndexFlatIP(dim)  # exact, deterministic
    index.add(embs)

    out_dir = os.path.join(RAG_ROOT, domain)
    os.makedirs(out_dir, exist_ok=True)
    faiss.write_index(index, os.path.join(out_dir, "faiss.index"))

    db_path = os.path.join(out_dir, "metadata.db")
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE docs (doc_id TEXT PRIMARY KEY, text TEXT, metadata_json TEXT, "
            "category TEXT, topic TEXT, institution TEXT)"
        )
        conn.execute(
            "CREATE VIRTUAL TABLE docs_fts USING fts5(doc_id, text, category, topic, institution)"
        )
        for d in docs:
            md = d.get("metadata", {})
            conn.execute(
                "INSERT INTO docs VALUES (?,?,?,?,?,?)",
                (d["doc_id"], d["text"], json.dumps(md, ensure_ascii=False),
                 str(md.get("category", "")), str(md.get("topic", "")),
                 str(md.get("institution", ""))),
            )
            conn.execute(
                "INSERT INTO docs_fts VALUES (?,?,?,?,?)",
                (d["doc_id"], d["text"], str(md.get("category", "")),
                 str(md.get("topic", "")), str(md.get("institution", ""))),
            )
        conn.commit()
    finally:
        conn.close()

    manifest = {"domain": domain, "docs": len(docs), "dim": dim,
                "embedding_model": model_name, "index": "IndexFlatIP"}
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    print(f"[Build] {domain}: {len(docs)} docs, dim={dim}, model={model_name}")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--domain", default=None, choices=list(DOMAINS))
    args = ap.parse_args()
    domains = [args.domain] if args.domain else list(DOMAINS)
    results = [build_domain(d) for d in domains]
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
