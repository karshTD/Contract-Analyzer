"""Celery-side Multi-RAG integration helpers.

Import from tasks.py to route each contract through the upgraded MCP server:

    from tasks_multirag import audit_via_mcp, stress_via_mcp, brief_via_mcp

Pipeline order per document:
    1. chunk contract (existing LangChain splitter)
    2. audit_via_mcp(contract_text)          -> 4-DB clause audit bundle
    3. stress_via_mcp(profile + risk feats)  -> deterministic + RF stress
    4. brief_via_mcp(audit, profile)         -> negotiation / redressal brief
    5. existing Groq report (unchanged) can cite the bundle

All HTTP calls have timeouts + graceful fallback so Celery never hard-fails
when MCP is cold-starting.
"""
from __future__ import annotations

import os
from typing import Any

import requests

# Read per-call (not only at import) so tests / env overrides apply.
DEFAULT_MCP_URL = "http://mcp_server:6000"
TIMEOUT = 30


def _mcp_url() -> str:
    return os.environ.get("MCP_SERVER_URL", DEFAULT_MCP_URL).rstrip("/")


def _safe_float(value: Any, default: float) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (ValueError, TypeError):
        return default


def _safe_int(value: Any, default: int) -> int:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (ValueError, TypeError):
        return default


def _post(path: str, payload: dict) -> dict | None:
    try:
        r = requests.post(f"{_mcp_url()}{path}", json=payload, timeout=TIMEOUT)
        if r.status_code == 200:
            try:
                body = r.json()
            except ValueError:
                return {"error": "MCP returned non-JSON response"}
            return body if isinstance(body, dict) else {"error": "MCP returned unexpected response"}
        return {"error": f"HTTP {r.status_code}", "body": r.text[:500]}
    except requests.exceptions.Timeout:
        return None if "health" in path else {"error": "MCP request timed out"}
    except Exception as e:
        return None if "health" in path else {"error": str(e)}


def audit_via_mcp(contract_text: str, top_k: int = 5, max_clauses: int = 20) -> dict:
    # MCP Pydantic schema requires contract_text min_length=20 — skip the
    # round-trip for empty/placeholder text and return the same fallback.
    if not isinstance(contract_text, str) or len(contract_text.strip()) < 20:
        return {"clauses": [], "contract_risk_features": {}}
    out = _post("/audit_contract_multi_rag",
                {"contract_text": contract_text, "top_k": _safe_int(top_k, 5),
                 "max_clauses": _safe_int(max_clauses, 20)})
    if not isinstance(out, dict) or "error" in out:
        return {"clauses": [], "contract_risk_features": {}}
    out.setdefault("clauses", [])
    out.setdefault("contract_risk_features", {})
    return out


def stress_via_mcp(profile: dict, risk_features: dict | None = None) -> dict:
    if not isinstance(profile, dict):
        profile = {}
    # Coerce: the worker may hand over numeric strings; the MCP Pydantic
    # StressInput schema requires real numbers.
    tenure_months = _safe_float(profile.get("tenure_months", 60), 60)
    emp = str(profile.get("employment_type", "salaried") or "salaried").lower()
    payload = {
        "age": _safe_int(profile.get("age", 35), 35),
        "monthly_income": _safe_float(
            profile.get("monthly_income", profile.get("income", 50000)), 50000),
        "loan_amount": _safe_float(profile.get("loan_amount", 500000), 500000),
        "interest_rate": _safe_float(profile.get("interest_rate", 10.0), 10.0),
        "tenure_years": round(tenure_months / 12, 2),
        "monthly_emi": _safe_float(
            profile.get("monthly_emi", profile.get("emi_amount", 11000)), 11000),
        "dependents": _safe_int(profile.get("dependents", 1), 1),
        "credit_score": _safe_int(profile.get("credit_score", 700), 700),
        "employment_type": emp,
        **(risk_features if isinstance(risk_features, dict) else {}),
    }
    out = _post("/run_financial_stress", payload)
    if not isinstance(out, dict) or "error" in out:
        return {"combined_stress_level": "UNKNOWN"}
    return out


def brief_via_mcp(audit_bundle: dict, borrower_profile: dict) -> dict:
    if not isinstance(audit_bundle, dict):
        audit_bundle = {}
    if not isinstance(borrower_profile, dict):
        borrower_profile = {}
    out = _post("/redressal_brief",
                {"audit_bundle": audit_bundle, "borrower_profile": borrower_profile})
    if not isinstance(out, dict) or "error" in out:
        return {"negotiation_points": []}
    out.setdefault("negotiation_points", [])
    return out


def multrag_health() -> dict:
    try:
        r = requests.get(f"{_mcp_url()}/multrag_health", timeout=10)
        body = r.json()
        return body if isinstance(body, dict) else {"multrag_available": False}
    except Exception as e:
        return {"multrag_available": False, "error": str(e)}
