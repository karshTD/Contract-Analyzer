"""MCP tools: 4-DB Multi-RAG audit + legal query + stress + redressal brief.

Exposes Pydantic-validated functions used by the upgraded Flask server:
  * audit_contract_multi_rag
  * query_legal_domain
  * run_financial_stress_analyzer (re-export from stress_analyzer)
  * generate_redressal_and_negotiation_brief
"""
from __future__ import annotations

import os
import sys
from typing import Any

try:
    from pydantic import BaseModel, Field  # type: ignore
except Exception:  # pragma: no cover
    class BaseModel:  # type: ignore
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

        def model_dump(self):
            return dict(self.__dict__)
    def Field(default=None, **kw):  # type: ignore
        return default

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(BASE_DIR)
# Make BOTH layouts importable: local package layout (contract_Analyzer/ on
# sys.path) and flat container layout (/app/*.py + /app/rag_engine/).
for _p in (PARENT, BASE_DIR, "/app", os.getcwd()):
    if _p and _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from rag_engine.deterministic_retriever import DeterministicRetriever  # noqa: E402
except ImportError:  # flat container layout: try rag_engine/ dir directly
    for _rp in (os.path.join(BASE_DIR, "rag_engine"),
                os.path.join(PARENT, "rag_engine"),
                "/app/rag_engine"):
        if os.path.isdir(_rp) and _rp not in sys.path:
            sys.path.insert(0, _rp)
    from deterministic_retriever import DeterministicRetriever  # type: ignore  # noqa: E402
try:
    from mcp_server.stress_analyzer import run_financial_stress_analyzer  # noqa: E402
except ImportError:  # flat container layout: /app/stress_analyzer.py
    from stress_analyzer import run_financial_stress_analyzer  # type: ignore  # noqa: E402

_RETRIEVER: DeterministicRetriever | None = None


def get_retriever() -> DeterministicRetriever:
    global _RETRIEVER
    if _RETRIEVER is None:
        rag_root = os.environ.get("MULTIRAG_ROOT") or None
        _RETRIEVER = (DeterministicRetriever(rag_root=rag_root)
                      if rag_root else DeterministicRetriever())
    return _RETRIEVER


def _clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    try:
        iv = int(value)
    except Exception:
        return default
    return max(lo, min(hi, iv))


# ---------------------------------------------------------------------------
# Tool schemas
# ---------------------------------------------------------------------------
class AuditInput(BaseModel):
    contract_text: str = Field(..., min_length=20)
    top_k: int = Field(5, ge=1, le=20)
    max_clauses: int = Field(20, ge=1, le=100)


class DomainQueryInput(BaseModel):
    domain: str = Field(...)
    query: str = Field(..., min_length=2)
    top_k: int = Field(8, ge=1, le=20)
    category: str | None = Field(None)
    topic: str | None = Field(None)
    institution: str | None = Field(None)


class RedressalInput(BaseModel):
    audit_bundle: dict = Field(...)
    borrower_profile: dict = Field(default_factory=dict)


ALLOWED_DOMAINS = ("rbi_guidelines", "consumer_laws", "data_protection_laws", "bank_tnc_corpus")


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def audit_contract_multi_rag(payload: dict) -> dict:
    inp = AuditInput(**payload)
    # Defense in depth: clamp even if called with a pre-validated model.
    top_k = _clamp_int(inp.top_k, 1, 20, 5)
    max_clauses = _clamp_int(inp.max_clauses, 1, 100, 20)
    r = get_retriever()
    bundle = r.audit_contract(inp.contract_text, top_k=top_k, max_clauses=max_clauses)
    # clause-level violation summary
    predatory_hits = 0
    max_sev = 0.0
    penal_flag = 0
    for c in bundle["clauses"]:
        for d in c["hits"].get("bank_tnc_corpus", []):
            md = d.get("metadata", {})
            if md.get("is_predatory"):
                predatory_hits += 1
                try:
                    max_sev = max(max_sev, float(md.get("severity_weight", 0)))
                except Exception:
                    pass
        if "penal" in (c.get("signals", {}).get("flags", []) or []):
            penal_flag = 1
    bundle["contract_risk_features"] = {
        "predatory_clause_count": predatory_hits,
        "max_clause_severity": round(max_sev, 3),
        "penal_stacking_flag": penal_flag,
    }
    return bundle


def query_legal_domain(payload: dict) -> dict:
    inp = DomainQueryInput(**payload)
    if inp.domain not in ALLOWED_DOMAINS:
        raise ValueError(f"domain must be one of {ALLOWED_DOMAINS}")
    filt = {k: v for k, v in
            (("category", inp.category), ("topic", inp.topic), ("institution", inp.institution)) if v}
    r = get_retriever()
    top_k = _clamp_int(inp.top_k, 1, 20, 8)
    docs = r.query_domain(inp.domain, inp.query, top_k=top_k, filters=filt or None)
    return {"domain": inp.domain, "query": inp.query, "filters": filt, "results": docs}


def generate_redressal_and_negotiation_brief(payload: dict) -> dict:
    inp = RedressalInput(**payload)
    bundle = inp.audit_bundle or {}
    profile = inp.borrower_profile or {}
    negotiation_points: list[dict] = []
    disclosure_gaps: list[str] = []
    escalation: list[str] = []
    seen = set()
    for c in bundle.get("clauses", []):
        flags = c.get("signals", {}).get("flags", [])
        for flag in flags:
            if flag in seen:
                continue
            seen.add(flag)
            mapping = {
                "foreclosure_lockin": ("Cap foreclosure charges & lock-in",
                                       "Ask for written foreclosure schedule; compare with floating-rate norms."),
                "spread_reset": ("Cap spread & demand reset notice",
                                 "Ask for spread cap, benchmark name, and 30-day reset notice in KFS."),
                "penal": ("Replace penal interest with disclosed penal charge",
                          "Penal charge must be disclosed, non-capitalised; ask for schedule."),
                "arbitration": ("Seek appointment parity in arbitration",
                                "Ask for mutual arbitrator appointment + nearby seat."),
                "unilateral": ("Remove unilateral variation",
                               "Require signed amendment; reject website-notice consent."),
                "data_access": ("Narrow data consent",
                               "Deny contacts/media/location; demand purpose + retention + erasure path."),
                "auto_debit": ("Cap auto-debit mandates",
                               "Limit sweep rights; use a separate EMI account."),
                "bundling": ("Unbundle insurance",
                             "Decline bundled insurance; ask for unbundled KFS."),
            }
            if flag in mapping:
                title, action = mapping[flag]
                negotiation_points.append({"signal": flag, "point": title, "action": action})
        nums = c.get("signals", {}).get("numbers", {})
        if nums and "KFS completeness" not in disclosure_gaps:
            disclosure_gaps.append("KFS completeness: verify APR, all charges, and reset terms appear in the KFS.")
    # market deviation from bank corpus
    bank_hits = [d for c in bundle.get("clauses", [])
                 for d in c.get("hits", {}).get("bank_tnc_corpus", [])]
    pred = [d for d in bank_hits if d.get("metadata", {}).get("is_predatory")]
    market_note = (f"Matched {len(pred)} predatory-style market clauses vs "
                   f"{len(bank_hits)} bank-corpus hits — negotiate flagged terms toward standard wording.")
    escalation = [
        "Step 1: Raise a written grievance with the lender's Grievance Redressal Officer (keep acknowledgement).",
        "Step 2: Escalate to the Internal Ombudsman / Nodal Officer if unresolved within stated turnaround.",
        "Step 3: Approach the RBI Integrated Ombudsman / consumer commission with KFS + clause evidence.",
    ]
    emi = profile.get("emi_amount") or profile.get("monthly_emi")
    inc = profile.get("income") or profile.get("monthly_income")
    personal = ""
    if emi and inc:
        try:
            personal = f"Borrower EMI-to-income is {float(emi) / float(inc) * 100:.1f}% — cite repayment strain in negotiation."
        except Exception:
            personal = ""
    return {
        "negotiation_points": negotiation_points,
        "disclosure_gaps": disclosure_gaps or ["Confirm KFS/APR/penal-charge disclosure completeness."],
        "market_deviation_note": market_note,
        "escalation_path": escalation,
        "borrower_note": personal,
        "citations_note": ("Findings cite retrieval-test paraphrases + market-corpus matches; "
                           "verify against official RBI circulars / bare Acts before legal action."),
    }
