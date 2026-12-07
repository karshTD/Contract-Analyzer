from flask import Flask, request, jsonify
import re
import sqlite3
import joblib
import pandas as pd
import numpy as np
import os

try:
    from pydantic import ValidationError as _ValidationError
except Exception:  # pydantic missing -> fallback models raise plain errors
    _ValidationError = None

app = Flask(__name__)


def _resolve_first(*candidates):
    """First existing path among candidates (env/container/local)."""
    for p in candidates:
        if p and os.path.exists(p):
            return p
    return None


def _resolve_write_target(env_key, *candidates):
    found = _resolve_first(os.environ.get(env_key), *candidates)
    if found:
        return found
    if os.environ.get(env_key):
        return os.environ[env_key]
    if os.path.isdir("/app"):
        return candidates[0]
    return candidates[-1]


_HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = _resolve_write_target(
    "STRESS_MODEL_PATH", "/app/stress_model.pkl",
    os.path.join(_HERE, "stress_model.pkl"))
DB_PATH = _resolve_write_target(
    "LOANS_DB", "/app/loans.db", os.path.join(_HERE, "loans.db"))

# Load model lazily — only when first request comes in
model = None


def _train_fallback():
    """Best-effort (re)train when the .pkl is missing. Tries both the
    package layout (mcp_server.train_model) and the flat container layout
    (/app/train_model.py), and accepts run()/run_ingestion()/main()."""
    tm = None
    for mod in ("mcp_server.train_model", "train_model"):
        try:
            __import__(mod)
            import sys as _sys
            tm = _sys.modules[mod]
            break
        except Exception:
            continue
    if tm is None:
        return False
    for fn in ("run", "run_ingestion", "main"):
        if hasattr(tm, fn):
            try:
                getattr(tm, fn)()
                return True
            except Exception:
                continue
    return False


def get_model():
    global model, MODEL_PATH
    if model is None:
        if not os.path.exists(MODEL_PATH):
            # Train on the fly if model doesn't exist
            _train_fallback()
            cand = _resolve_first(
                os.environ.get("STRESS_MODEL_PATH"),
                "/app/stress_model.pkl",
                os.path.join(_HERE, "stress_model.pkl"))
            if cand:
                MODEL_PATH = cand
        model = joblib.load(MODEL_PATH)
    return model

print("[MCP] Server starting...")


def _payload():
    """None-safe JSON body (always a dict)."""
    try:
        data = request.get_json(force=True, silent=True)
    except Exception:
        data = None
    return data if isinstance(data, dict) else {}


def _validation_error_response(e):
    """Pydantic v2 ValidationError -> structured 400 JSON."""
    details = None
    try:
        if _ValidationError is not None and isinstance(e, _ValidationError):
            details = [
                {"loc": list(err.get("loc", [])), "msg": err.get("msg"),
                 "type": err.get("type")}
                for err in e.errors()
            ]
    except Exception:
        details = None
    body = {"error": "validation_error", "message": str(e)}
    if details is not None:
        body["details"] = details
    return jsonify(body), 400


def _is_validation_error(e):
    return _ValidationError is not None and isinstance(e, _ValidationError)


# -- SELECT-only guard (hardened) -------------------------------------------
_SQL_LINE_COMMENT = re.compile(r"--[^\n]*")
_SQL_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
# keywords forbidden anywhere outside string literals
_SQL_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|ATTACH|DETACH|PRAGMA|REINDEX|"
    r"VACUUM|REPLACE|TRUNCATE|GRANT|REVOKE|COPY|CALL|EXEC|EXECUTE|WITH|EXPLAIN|"
    r"ANALYZE)\b", re.I)


def _strip_sql_comments(sql):
    prev = None
    out = sql
    # iterate: block comments may nest across line-comment stripping
    while prev != out:
        prev = out
        out = _SQL_BLOCK_COMMENT.sub(" ", out)
        out = _SQL_LINE_COMMENT.sub(" ", out)
    return out


def _strip_sql_literals(sql):
    """Replace '...', "...", `...` literals with spaces (for keyword scan)."""
    return re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`", " ", sql)


def _is_safe_select(sql):
    """True only for a single SELECT statement: comments stripped, exactly
    one statement (no stray ';'), leading keyword SELECT, and no forbidden
    DDL/DML/pragma keywords outside string literals."""
    if not isinstance(sql, str):
        return False
    cleaned = _strip_sql_comments(sql).strip()
    if not cleaned:
        return False
    if not re.match(r"(?i)\ASELECT\b", cleaned):
        return False
    # single statement: at most one trailing semicolon
    body = cleaned
    if body.endswith(";"):
        body = body[:-1]
    if ";" in _strip_sql_literals(body):
        return False
    if _SQL_FORBIDDEN.search(_strip_sql_literals(cleaned)):
        return False
    return True

# ── Tool 1: Predict Financial Stress ───────────────────────────
@app.route("/predict_stress", methods=["POST"])
def predict_stress():
    data = _payload()
    try:
        m = get_model()
        employment_map = {"salaried": 0, "business": 1}
        employment_encoded = employment_map.get(
            str(data.get("employment_type", "salaried")).lower(), 0
        )
        features = np.array([[
            data.get("age", 35),
            data.get("monthly_income", 50000),
            data.get("loan_amount", 500000),
            data.get("interest_rate", 10.0),
            data.get("tenure_years", 5),
            data.get("monthly_emi", 10000),
            data.get("dependents", 1),
            data.get("credit_score", 700),
            employment_encoded
        ]])
        prediction = m.predict(features)[0]
        probability = m.predict_proba(features)[0]
        return jsonify({
            "stress_level": "High" if prediction == 1 else "Low",
            "stress_probability": round(float(probability[1]), 3),
            "risk_flag": bool(prediction == 1)
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 400


# ── Tool 2: Query Loan Database ─────────────────────────────────
@app.route("/query_loans", methods=["POST"])
def query_loans():
    """
    Input: SQL query string
    Output: query results as JSON
    """
    data = _payload()
    query = data.get("query", "")

    # Safety check — only single SELECT statements allowed (comments
    # stripped, no stacked statements, no DDL/DML/pragma keywords).
    if not _is_safe_select(query):
        return jsonify({"error": "Only single SELECT queries allowed"}), 400

    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query(query, conn)
        conn.close()

        return jsonify({
            "results": df.to_dict(orient="records"),
            "row_count": len(df)
        })

    except Exception as e:
        return jsonify({"error": str(e)}), 400


# ── Tool 3: Get Loan Statistics ─────────────────────────────────
@app.route("/loan_stats", methods=["GET"])
def loan_stats():
    """
    Returns summary statistics about the loan dataset
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query("SELECT * FROM loans", conn)
        conn.close()

        high_stress = df[df["stress_level"] == "High"]
        low_stress = df[df["stress_level"] == "Low"]

        return jsonify({
            "total_loans": len(df),
            "high_stress_count": len(high_stress),
            "low_stress_count": len(low_stress),
            "avg_interest_rate_high_stress": round(high_stress["interest_rate"].mean(), 2),
            "avg_interest_rate_low_stress": round(low_stress["interest_rate"].mean(), 2),
            "avg_emi_high_stress": round(high_stress["monthly_emi"].mean(), 2),
            "avg_emi_low_stress": round(low_stress["monthly_emi"].mean(), 2),
            "high_stress_rate": round(len(high_stress) / len(df) * 100, 1)
        })

    except Exception as e:
        return jsonify({"error": str(e)}), 400


# ── Upgraded Multi-RAG tools (Pydantic-validated, deterministic) ───
try:
    from mcp_server.multi_rag_tools import (
        audit_contract_multi_rag as _audit,
        query_legal_domain as _qdomain,
        generate_redressal_and_negotiation_brief as _brief,
    )
    from mcp_server.stress_analyzer import run_financial_stress_analyzer as _stress
    _MULTIRAG_AVAILABLE = True
except Exception as _e:  # local-run fallback (no package prefix)
    try:
        import multi_rag_tools as _mrt  # type: ignore
        import stress_analyzer as _sa  # type: ignore
        _audit, _qdomain, _brief, _stress = (
            _mrt.audit_contract_multi_rag, _mrt.query_legal_domain,
            _mrt.generate_redressal_and_negotiation_brief,
            _sa.run_financial_stress_analyzer)
        _MULTIRAG_AVAILABLE = True
    except Exception as _e2:
        _MULTIRAG_AVAILABLE = False
        _IMPORT_ERROR = f"{_e} | {_e2}"


@app.route("/audit_contract_multi_rag", methods=["POST"])
def audit_contract_multi_rag():
    if not _MULTIRAG_AVAILABLE:
        return jsonify({"error": f"multi-RAG unavailable: {_IMPORT_ERROR}"}), 501
    try:
        return jsonify(_audit(_payload())), 200
    except Exception as e:
        if _is_validation_error(e):
            return _validation_error_response(e)
        return jsonify({"error": str(e)}), 400


@app.route("/query_legal_domain", methods=["POST"])
def query_legal_domain():
    if not _MULTIRAG_AVAILABLE:
        return jsonify({"error": f"multi-RAG unavailable: {_IMPORT_ERROR}"}), 501
    try:
        return jsonify(_qdomain(_payload())), 200
    except Exception as e:
        if _is_validation_error(e):
            return _validation_error_response(e)
        return jsonify({"error": str(e)}), 400


@app.route("/run_financial_stress", methods=["POST"])
def run_financial_stress():
    if not _MULTIRAG_AVAILABLE:
        return jsonify({"error": f"stress analyzer unavailable: {_IMPORT_ERROR}"}), 501
    try:
        return jsonify(_stress(_payload())), 200
    except Exception as e:
        if _is_validation_error(e):
            return _validation_error_response(e)
        return jsonify({"error": str(e)}), 400


@app.route("/redressal_brief", methods=["POST"])
def redressal_brief():
    if not _MULTIRAG_AVAILABLE:
        return jsonify({"error": f"brief unavailable: {_IMPORT_ERROR}"}), 501
    try:
        return jsonify(_brief(_payload())), 200
    except Exception as e:
        if _is_validation_error(e):
            return _validation_error_response(e)
        return jsonify({"error": str(e)}), 400


@app.route("/multrag_health", methods=["GET"])
def multrag_health():
    info = {"multrag_available": _MULTIRAG_AVAILABLE}
    if _MULTIRAG_AVAILABLE:
        try:
            from mcp_server.multi_rag_tools import get_retriever  # type: ignore
            r = get_retriever()
        except Exception:
            try:
                import multi_rag_tools as _mrt  # type: ignore
                r = _mrt.get_retriever()
            except Exception as e:
                return jsonify({**info, "error": str(e)}), 200
        domains = {}
        for d, di in r.domains.items():
            ntotal = 0
            try:
                ntotal = int(di.index.ntotal) if di.index is not None else 0
            except Exception:
                pass
            domains[d] = {"faiss_vectors": ntotal,
                          "lexical": bool(di.conn is not None)}
        info["domains"] = domains
    else:
        info["error"] = _IMPORT_ERROR
    return jsonify(info)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=6000, debug=False)