"""Upgraded Financial Stress Analyzer — deterministic math + RandomForest.

Combines:
  * deterministic loan maths (EMI from principal/rate/tenure, DTI, total
    interest, penal-charge stacking, missed-payment scenario), and
  * the existing RandomForest stress model (stress_model.pkl / loans.db)
    with NEW contract-risk features (predatory clause counts from the
    multi-RAG audit bundle).

No invented law: outputs cite retrieved themes + computed numbers only.
"""
from __future__ import annotations

import math
import os
from typing import Any

try:
    from pydantic import BaseModel, Field  # type: ignore
except Exception:  # minimal fallback if pydantic missing
    class BaseModel:  # type: ignore
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

        def model_dump(self):
            return dict(self.__dict__)
    def Field(default=None, **kw):  # type: ignore
        return default

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_CANDIDATES = [
    os.environ.get("STRESS_MODEL_PATH") or "",
    "/app/stress_model.pkl",
    os.path.join(BASE_DIR, "stress_model.pkl"),
]
DB_CANDIDATES = [
    os.environ.get("LOANS_DB") or "",
    "/app/loans.db",
    os.path.join(BASE_DIR, "loans.db"),
]


class StressInput(BaseModel):
    age: int = Field(35, ge=18, le=100)
    monthly_income: float = Field(50000, gt=0)
    loan_amount: float = Field(500000, gt=0)
    interest_rate: float = Field(10.0, ge=0, le=60)
    tenure_years: float = Field(5.0, gt=0, le=35)
    monthly_emi: float = Field(10000, gt=0)
    dependents: int = Field(1, ge=0, le=10)
    credit_score: int = Field(700, ge=300, le=900)
    employment_type: str = Field("salaried")
    # NEW: contract-risk features from multi-RAG audit
    predatory_clause_count: int = Field(0, ge=0, le=100)
    max_clause_severity: float = Field(0.0, ge=0.0, le=1.0)
    penal_stacking_flag: int = Field(0, ge=0, le=1)


def emi_formula(principal: float, annual_rate_pct: float, tenure_months: int) -> float:
    """Standard EMI. Edge cases: non-positive principal or tenure -> 0.0;
    zero/negative rate -> straight-line principal/tenure (no interest)."""
    try:
        tenure_months = int(tenure_months)
    except Exception:
        return 0.0
    if tenure_months <= 0:
        return 0.0
    try:
        principal = float(principal)
    except Exception:
        return 0.0
    if not (principal > 0):
        return 0.0
    try:
        r = float(annual_rate_pct) / 1200.0
    except Exception:
        r = 0.0
    if r <= 0:
        return principal / tenure_months
    return principal * r * (1 + r) ** tenure_months / ((1 + r) ** tenure_months - 1)


def deterministic_math(inp: StressInput) -> dict:
    months = int(round(inp.tenure_years * 12))
    theo_emi = emi_formula(inp.loan_amount, inp.interest_rate, months)
    emi_gap = inp.monthly_emi - theo_emi
    dti = inp.monthly_emi / inp.monthly_income if inp.monthly_income else 0.0
    total_payable = inp.monthly_emi * months
    total_interest = max(0.0, total_payable - inp.loan_amount)
    # penal stacking scenario: 2 missed EMIs, Rs 500 + 2% penal each
    penal_each = 500 + 0.02 * inp.monthly_emi
    stacked_2miss = penal_each * 2
    # stress score 0..1 from transparent components
    score = 0.0
    score += min(0.4, max(0.0, (dti - 0.3)) * 1.2)          # DTI pressure
    score += min(0.2, max(0.0, (750 - inp.credit_score)) / 1500)  # credit
    score += min(0.25, inp.predatory_clause_count * 0.05 + inp.max_clause_severity * 0.15)
    score += min(0.15, inp.penal_stacking_flag * 0.15)
    level = "High" if score >= 0.5 else ("Medium" if score >= 0.3 else "Low")
    return {
        "theoretical_emi": round(theo_emi, 2),
        "emi_gap_vs_theory": round(emi_gap, 2),
        "dti_ratio": round(dti, 4),
        "total_payable": round(total_payable, 2),
        "total_interest": round(total_interest, 2),
        "penal_stack_2miss_estimate": round(stacked_2miss, 2),
        "deterministic_score": round(score, 3),
        "deterministic_level": level,
    }


_model = None


def _model_path() -> str | None:
    for p in MODEL_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def rf_predict(inp: StressInput) -> dict:
    """Run the legacy RandomForest on the 9 original features.

    Contract-risk features adjust the probability transparently (+0.02 per
    predatory clause, capped) instead of silently changing the model input,
    keeping the sklearn model compatible with its training schema.
    """
    import joblib
    import numpy as np
    global _model
    mp = _model_path()
    if mp is None:
        return {"rf_available": False, "stress_level": "Unknown", "stress_probability": 0.0}
    if _model is None:
        _model = joblib.load(mp)
    emp_map = {"salaried": 0, "business": 1}
    emp = emp_map.get(str(inp.employment_type).lower(), 0)
    feats = np.array([[
        inp.age, inp.monthly_income, inp.loan_amount, inp.interest_rate,
        inp.tenure_years, inp.monthly_emi, inp.dependents, inp.credit_score, emp,
    ]])
    pred = _model.predict(feats)[0]
    proba = _model.predict_proba(feats)[0]
    base_p = float(proba[1]) if len(proba) > 1 else float(proba[0])
    adj = min(0.25, inp.predatory_clause_count * 0.02 + inp.max_clause_severity * 0.05
              + inp.penal_stacking_flag * 0.05)
    p = min(0.999, base_p + adj)
    level = "High" if (pred == 1 or p >= 0.5) else "Low"
    return {"rf_available": True, "stress_level": level,
            "stress_probability": round(p, 3), "rf_base_probability": round(base_p, 3),
            "contract_risk_uplift": round(adj, 3)}


def run_financial_stress_analyzer(payload: dict) -> dict:
    inp = StressInput(**payload)
    math_out = deterministic_math(inp)
    rf_out = rf_predict(inp)
    combined_p = rf_out.get("stress_probability", math_out["deterministic_score"])
    if isinstance(combined_p, (int, float)) and rf_out.get("rf_available"):
        combined_p = round(0.5 * combined_p + 0.5 * math_out["deterministic_score"], 3)
    else:
        combined_p = math_out["deterministic_score"]
    level = ("High" if combined_p >= 0.5 else ("Medium" if combined_p >= 0.3 else "Low"))
    return {
        "inputs": inp.model_dump() if hasattr(inp, "model_dump") else dict(payload),
        "deterministic_math": math_out,
        "rf_model": rf_out,
        "combined_stress_probability": combined_p,
        "combined_stress_level": level,
        "risk_flag": bool(level == "High"),
    }
