"""Deterministic Multi-RAG retriever across 4 isolated legal/banking databases.

For EACH of the 4 databases (rbi_guidelines, consumer_laws,
data_protection_laws, bank_tnc_corpus) the retriever runs:

  1. Lexical/metadata search via SQLite FTS5 (+ optional column filters).
  2. Exact dense search via FAISS IndexFlatIP (cosine on normalised vectors,
     fixed seeds, deterministic doc_id tie-break — no ANN nondeterminism).

Fusion is deterministic Reciprocal Rank Fusion (RRF, k=60) over the union of
both ranked lists, with doc_id as final tie-break. No sampling, no threads
with shared RNG, deterministic sort everywhere.

Also includes:
  * clause decomposition + deterministic signal extraction
    (interest/APR/penal numbers, lock-in/foreclosure, arbitration, data-access)
  * cross-domain audit bundle per clause
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass, field

import numpy as np

try:
    import faiss  # type: ignore
except Exception:  # pragma: no cover
    faiss = None

from .embeddings import embed

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAG_ROOT = os.environ.get("MULTIRAG_ROOT") or os.path.join(BASE_DIR, "data", "multi_rag")
DOMAINS = ("rbi_guidelines", "consumer_laws", "data_protection_laws", "bank_tnc_corpus")

RRF_K = 60
_MAX_TOP_K = 100
_MAX_CLAUSES = 100


def _clamp_top_k(top_k: int, default: int = 10) -> int:
    try:
        k = int(top_k)
    except Exception:
        return default
    return max(1, min(_MAX_TOP_K, k))


def _check_domain(domain: str) -> None:
    if domain not in DOMAINS:
        raise ValueError(f"unknown domain {domain!r}; expected one of {list(DOMAINS)}")

NUM_PATTERNS = {
    "interest_pct": re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:p\.?a\.?|per annum|interest|apr)?", re.I),
    "penal_charge": re.compile(r"penal[^.]{0,60}?(\d+(?:\.\d+)?)\s*%|Rs\.?\s*([\d,]+)[^.]{0,30}?penal", re.I),
    "months": re.compile(r"(\d+)\s*months?", re.I),
    "days": re.compile(r"(\d+)\s*days?", re.I),
}
FLAG_PATTERNS = {
    "foreclosure_lockin": re.compile(r"foreclos|prepay|pre-payment|lock-?in|part-payment", re.I),
    "spread_reset": re.compile(r"spread|reset|benchmark|floating|repo|mclr", re.I),
    "penal": re.compile(r"penal|default interest|late fee|bounce", re.I),
    "arbitration": re.compile(r"arbitrat|sole arbitrator|seat|venue|jurisdiction", re.I),
    "unilateral": re.compile(r"unilateral|sole discretion|without (prior )?notice|amend at any time", re.I),
    "data_access": re.compile(r"contact|call log|media|gallery|location|device|biometric|scrap", re.I),
    "auto_debit": re.compile(r"nach|auto-?debit|standing instruction|sweep|set-?off", re.I),
    "bundling": re.compile(r"bundl|insurance.*mandatory|tied|conditioned on.*insurance", re.I),
}


def extract_signals(clause: str) -> dict:
    signals: dict = {"numbers": {}, "flags": []}
    for name, pat in NUM_PATTERNS.items():
        m = pat.findall(clause)
        if m:
            flat = [x for grp in m for x in (grp if isinstance(grp, tuple) else (grp,)) if x]
            signals["numbers"][name] = flat[:5]
    for name, pat in FLAG_PATTERNS.items():
        if pat.search(clause):
            signals["flags"].append(name)
    return signals


def split_clauses(contract_text: str, max_chars: int = 1200) -> list[str]:
    parts = re.split(r"\n\s*\n|(?<=[.;])\s*(?=\d+\.\s+[A-Z])", contract_text)
    clauses: list[str] = []
    for p in parts:
        p = p.strip()
        if len(p) < 40:
            continue
        while len(p) > max_chars:
            cut = p.rfind(". ", 0, max_chars)
            cut = cut if cut > 200 else max_chars
            clauses.append(p[:cut].strip())
            p = p[cut:].strip()
        if p:
            clauses.append(p)
    return clauses


@dataclass
class DomainIndex:
    domain: str
    index: object = None
    conn: sqlite3.Connection | None = None
    doc_ids: list[str] = field(default_factory=list)
    dim: int = 384


class DeterministicRetriever:
    """Loads the 4 isolated DBs and serves deterministic fused retrieval."""

    def __init__(self, rag_root: str = RAG_ROOT):
        self.rag_root = rag_root
        self.domains: dict[str, DomainIndex] = {}
        for d in DOMAINS:
            self.domains[d] = self._load(d)

    def _load(self, domain: str) -> DomainIndex:
        di = DomainIndex(domain=domain)
        idx_path = os.path.join(self.rag_root, domain, "faiss.index")
        db_path = os.path.join(self.rag_root, domain, "metadata.db")
        if faiss is not None and os.path.exists(idx_path):
            try:
                di.index = faiss.read_index(idx_path)
            except Exception:
                di.index = None
            else:
                try:
                    di.dim = di.index.d
                except Exception:
                    pass
        if os.path.exists(db_path):
            try:
                conn = sqlite3.connect(db_path)
            except Exception:
                conn = None
            if conn is not None:
                try:
                    conn.execute("PRAGMA query_only=ON;")
                except Exception:
                    pass
                di.conn = conn
                try:
                    rows = conn.execute("SELECT doc_id FROM docs ORDER BY doc_id").fetchall()
                    di.doc_ids = [r[0] for r in rows]
                except Exception:
                    di.doc_ids = []
        return di

    # -- per-channel searches (deterministic) ---------------------------
    def lexical_search(self, domain: str, query: str, top_k: int = 10,
                       filters: dict | None = None) -> list[tuple[str, float]]:
        _check_domain(domain)
        top_k = _clamp_top_k(top_k)
        di = self.domains[domain]
        if di.conn is None:
            return []
        # FTS5 MATCH with quoted query fallback to LIKE; deterministic ORDER BY doc_id
        q = " ".join(re.findall(r"[A-Za-z0-9%]+", query))[:400]
        where_extra = ""
        params: list = []
        if filters:
            for col in ("category", "topic", "institution"):
                if filters.get(col):
                    where_extra += f" AND {col} = ?"
                    params.append(filters[col])
        try:
            sql = ("SELECT doc_id FROM docs_fts WHERE docs_fts MATCH ? "
                   f"{('AND doc_id IN (SELECT doc_id FROM docs WHERE 1=1' + where_extra + ')') if where_extra else ''} "
                   "ORDER BY doc_id LIMIT ?")
            # simpler: run MATCH then filter in python for determinism
            rows = di.conn.execute(
                "SELECT doc_id FROM docs_fts WHERE docs_fts MATCH ? ORDER BY doc_id LIMIT ?",
                (q if q else '""', top_k * 4)).fetchall()
        except Exception:
            rows = di.conn.execute(
                "SELECT doc_id FROM docs WHERE text LIKE ? ORDER BY doc_id LIMIT ?",
                (f"%{q[:60]}%", top_k * 4)).fetchall()
        cands = [r[0] for r in rows]
        if where_extra and filters:
            keep = []
            for doc_id in cands:
                try:
                    r = di.conn.execute(
                        "SELECT category, topic, institution FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
                    ok = True
                    for col, idx in (("category", 0), ("topic", 1), ("institution", 2)):
                        if filters.get(col) and (r[idx] if r else "") != filters[col]:
                            ok = False
                    if ok:
                        keep.append(doc_id)
                except Exception:
                    continue
            cands = keep
        # rank: position in doc_id-sorted FTS hit list => score 1/(rank+1)
        return [(doc_id, 1.0 / (r + 1)) for r, doc_id in enumerate(cands[:top_k])]

    def dense_search(self, domain: str, query: str, top_k: int = 10) -> list[tuple[str, float]]:
        _check_domain(domain)
        top_k = _clamp_top_k(top_k)
        di = self.domains[domain]
        # Graceful degradation: no FAISS index or no doc_id ordering -> []
        if di.index is None or not di.doc_ids:
            return []
        qv, _ = embed([query])
        qv = np.ascontiguousarray(qv.astype(np.float32))
        index = di.index
        # need doc_id order aligned with index rows: manifest order was doc_id-sorted
        if not di.doc_ids:
            return []
        k = min(top_k, index.ntotal)
        if k <= 0:
            return []
        scores, idxs = index.search(qv, k)
        pairs = []
        for s, j in zip(scores[0].tolist(), idxs[0].tolist()):
            if 0 <= j < len(di.doc_ids):
                pairs.append((di.doc_ids[j], float(s)))
        # deterministic: sort by (-score, doc_id)
        pairs.sort(key=lambda x: (-x[1], x[0]))
        return pairs[:top_k]

    # -- fusion ----------------------------------------------------------
    @staticmethod
    def rrf_fuse(ranked_lists: list[list[tuple[str, float]]], k: int = RRF_K,
                 top_k: int = 10) -> list[tuple[str, float]]:
        acc: dict[str, float] = {}
        for lst in ranked_lists:
            # deterministic rank: order given, tie already broken upstream
            for rank, (doc_id, _s) in enumerate(lst):
                acc[doc_id] = acc.get(doc_id, 0.0) + 1.0 / (k + rank + 1)
        fused = sorted(acc.items(), key=lambda x: (-x[1], x[0]))
        return fused[:top_k]

    def fetch_docs(self, domain: str, doc_ids: list[str]) -> list[dict]:
        _check_domain(domain)
        di = self.domains[domain]
        out = []
        if di.conn is None:
            return out
        for doc_id in doc_ids:
            try:
                row = di.conn.execute(
                    "SELECT doc_id, text, metadata_json FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
            except Exception:
                continue
            if row:
                try:
                    md = json.loads(row[2] or "{}")
                except Exception:
                    md = {}
                out.append({"doc_id": row[0], "text": row[1], "metadata": md, "domain": domain})
        # keep fused order
        order = {d: i for i, d in enumerate(doc_ids)}
        out.sort(key=lambda d: order.get(d["doc_id"], 10**9))
        return out

    def query_domain(self, domain: str, query: str, top_k: int = 8,
                     filters: dict | None = None) -> list[dict]:
        _check_domain(domain)
        top_k = _clamp_top_k(top_k, default=8)
        lex = self.lexical_search(domain, query, top_k=top_k, filters=filters)
        dense = self.dense_search(domain, query, top_k=top_k)
        fused = self.rrf_fuse([lex, dense], top_k=top_k)
        docs = self.fetch_docs(domain, [d for d, _ in fused])
        score_map = dict(fused)
        for d in docs:
            d["rrf_score"] = round(score_map.get(d["doc_id"], 0.0), 6)
        return docs

    # -- clause-level multi-DB audit ------------------------------------
    def audit_clause(self, clause: str, top_k: int = 5) -> dict:
        top_k = _clamp_top_k(top_k, default=5)
        signals = extract_signals(clause)
        per_domain: dict[str, list[dict]] = {}
        for d in DOMAINS:
            per_domain[d] = self.query_domain(d, clause, top_k=top_k)
        return {"clause": clause[:2000], "signals": signals, "hits": per_domain}

    def audit_contract(self, contract_text: str, top_k: int = 5,
                       max_clauses: int = 20) -> dict:
        top_k = _clamp_top_k(top_k, default=5)
        try:
            max_clauses = int(max_clauses)
        except Exception:
            max_clauses = 20
        max_clauses = max(1, min(_MAX_CLAUSES, max_clauses))
        clauses = split_clauses(contract_text)[:max_clauses]
        results = [self.audit_clause(c, top_k=top_k) for c in clauses]
        return {"clauses": results, "total_clauses": len(clauses),
                "domains": list(DOMAINS)}
