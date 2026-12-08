from flask import Flask, request, jsonify
from celery import Celery
import os
import uuid
import re
import requests as http_requests
from flask_cors import CORS
from flask_jwt_extended import (
    JWTManager, create_access_token, jwt_required, get_jwt_identity
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)
CORS(app, origins=["http://localhost:3006", "http://localhost:3000", "https://contract-analyzer-ecru.vercel.app"], supports_credentials=True)

app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50MB limit
app.config['JWT_SECRET_KEY'] = os.environ.get('JWT_SECRET_KEY', 'super-secret-change-in-prod')
app.config['JWT_ACCESS_TOKEN_EXPIRES'] = False  # tokens don't expire (adjust if needed)

jwt = JWTManager(app)


# ---------------------------------------------------------------------------
# JSON error handlers — the frontend's request() helper always calls
# res.json(), so EVERY error path must return JSON, never Flask's default
# HTML error pages.
# ---------------------------------------------------------------------------

@jwt.unauthorized_loader
def _jwt_missing_token(reason):
    return jsonify({"error": f"Authorization required: {reason}"}), 401


@jwt.invalid_token_loader
def _jwt_invalid_token(reason):
    return jsonify({"error": f"Invalid token: {reason}"}), 422


@jwt.expired_token_loader
def _jwt_expired(jwt_header, jwt_payload):
    return jsonify({"error": "Token has expired. Please log in again."}), 401


@jwt.needs_fresh_token_loader
def _jwt_needs_fresh(jwt_header, jwt_payload):
    return jsonify({"error": "Fresh token required."}), 401


@jwt.revoked_token_loader
def _jwt_revoked(jwt_header, jwt_payload):
    return jsonify({"error": "Token has been revoked. Please log in again."}), 401


@app.errorhandler(400)
def _handle_400(e):
    return jsonify({"error": "Bad request"}), 400


@app.errorhandler(404)
def _handle_404(e):
    return jsonify({"error": "Not found"}), 404


@app.errorhandler(405)
def _handle_405(e):
    return jsonify({"error": "Method not allowed"}), 405


@app.errorhandler(413)
def _handle_413(e):
    return jsonify({"error": "File too large. Maximum size is 50MB."}), 413


@app.errorhandler(500)
def _handle_500(e):
    return jsonify({"error": "Internal server error"}), 500


@app.route("/health", methods=["GET"])
def health():
    """Liveness probe (additive — frontend does not depend on it)."""
    return jsonify({"status": "ok"}), 200

BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://localhost:6379/0")
RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", "redis://localhost:6379/0")

celery = Celery(app.name, broker=BROKER_URL, backend=RESULT_BACKEND)

UPLOAD_FOLDER = "/uploads"

# ---------------------------------------------------------------------------
# In-memory user store  {email -> {id, name, email, password_hash}}
# Resets on server restart — fine for a PBL/demo project
# ---------------------------------------------------------------------------
_users: dict = {}


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@app.route("/auth/register", methods=["POST"])
def auth_register():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not name or not email or not password:
        return jsonify({"error": "name, email and password are required"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400
    if email in _users:
        return jsonify({"error": "Email already registered"}), 409

    user_id = str(uuid.uuid4())
    _users[email] = {
        "id": user_id,
        "name": name,
        "email": email,
        "password_hash": generate_password_hash(password),
    }
    token = create_access_token(identity=user_id, additional_claims={"email": email, "name": name})
    return jsonify({
        "token": token,
        "user": {"id": user_id, "email": email, "name": name},
    }), 201


@app.route("/auth/login", methods=["POST"])
def auth_login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    user = _users.get(email)
    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "Invalid email or password"}), 401

    token = create_access_token(
        identity=user["id"],
        additional_claims={"email": user["email"], "name": user["name"]},
    )
    return jsonify({
        "token": token,
        "user": {"id": user["id"], "email": user["email"], "name": user["name"]},
    })


@app.route("/auth/me", methods=["GET"])
@jwt_required()
def auth_me():
    user_id = get_jwt_identity()
    user = next((u for u in _users.values() if u["id"] == user_id), None)
    if not user:
        return jsonify({"error": "User not found"}), 404
    return jsonify({"id": user["id"], "email": user["email"], "name": user["name"]})


# ---------------------------------------------------------------------------
# Contract routes  (protected — require a valid JWT Bearer token)
# ---------------------------------------------------------------------------

@app.route("/upload", methods=["POST"])
@jwt_required()
def upload():
    # Identity check: token must belong to a known user (guards against
    # tokens signed with a different secret / orphaned user ids).
    user_id = get_jwt_identity()
    if not user_id or not any(u["id"] == user_id for u in _users.values()):
        return jsonify({"error": "User not found for this token"}), 404

    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]

    if file.filename == "":
        return jsonify({"error": "No file selected"}), 400

    if not file.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Only PDF files accepted"}), 400

    # secure_filename blocks path-traversal names like "../../etc/passwd".
    safe_name = secure_filename(file.filename)
    if not safe_name:
        return jsonify({"error": "Invalid filename"}), 400

    try:
        os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    except OSError:
        return jsonify({"error": "Upload storage unavailable"}), 500

    filepath = os.path.join(UPLOAD_FOLDER, safe_name)
    try:
        file.save(filepath)
    except Exception:
        return jsonify({"error": "Failed to save uploaded file"}), 500

    # Read financial profile fields sent by the frontend form.
    # Safe defaults ensure the task never crashes when fields are absent.
    def _int(key, default):
        try:
            return int(request.form.get(key, default))
        except (ValueError, TypeError):
            return default

    def _float(key, default):
        try:
            return float(request.form.get(key, default))
        except (ValueError, TypeError):
            return default

    financial_profile = {
        "age":             _int("age", 35),
        "income":          _float("income", 50000),
        "loan_amount":     _float("loan_amount", 500000),
        "emi_amount":      _float("emi_amount", 11000),
        "tenure_months":   _int("tenure_months", 60),
        "credit_score":    _int("credit_score", 700),
        "employment_type": request.form.get("employment_type", "Salaried"),
        "loan_type":       request.form.get("loan_type", "Personal Loan"),
    }

    try:
        task = celery.send_task(
            "tasks.process_document",
            args=[filepath],
            kwargs={"financial_profile": financial_profile},
        )
    except Exception as e:
        # Broker down etc. — must still be JSON, never an HTML 500 page.
        return jsonify({"error": f"Failed to queue analysis task: {e}"}), 503

    return jsonify({
        "message": "File received. Processing started.",
        "task_id": task.id,
        "filename": safe_name,
    }), 202


STAGE_NAMES = {
    1: "Uploading Document",
    2: "Extracting Text",
    3: "Analyzing Clauses",
    4: "Matching Complaints",
    5: "Generating Risk Report",
    6: "Finalizing Analysis",
}

def _infer_stage(result):
    # Celery meta may be None, a string (RETRY info), or a partial dict —
    # never assume it is a populated dict.
    if not isinstance(result, dict) or not result:
        return 1
    if result.get("risk_report"):
        return 6
    if result.get("stress_analysis"):
        return 5
    if result.get("flagged_clauses"):
        return 4
    if result.get("total_chunks", 0) > 0:
        return 3
    if result.get("total_elements", 0) > 0:
        return 2
    return 1

def _extract_risk_level(report):
    if not isinstance(report, str) or not report:
        return None
    # Word boundaries avoid false hits on words like "highlight".
    upper = report.upper()
    if re.search(r"\bHIGH\b", upper):
        return "HIGH"
    if re.search(r"\bMEDIUM\b", upper):
        return "MEDIUM"
    if re.search(r"\bLOW\b", upper):
        return "LOW"
    return None

def _normalise_flagged_clauses(flagged):
    """Accept legacy dicts AND plain-string clauses; always return the
    {clause, score, matched_complaint} shape the frontend consumes."""
    normalised = []
    if not isinstance(flagged, list):
        return normalised
    for c in flagged:
        if isinstance(c, str):
            normalised.append({
                "clause": c,
                "score": 0,
                "matched_complaint": "",
            })
        elif isinstance(c, dict):
            normalised.append({
                "clause": c.get("contract_chunk", c.get("clause", "")),
                "score": c.get("similarity_score", c.get("score", 0)),
                "matched_complaint": c.get("matched_complaint", c.get("similar_complaint", "")),
            })
    return normalised

def _passthrough_multirag(result):
    """Additive multi-RAG keys only — never alters legacy response shapes."""
    extra = {}
    if isinstance(result, dict):
        for key in ("multi_rag_audit", "multi_rag_stress", "redressal_brief"):
            if key in result:
                extra[key] = result[key]
    return extra

@app.route("/status/<task_id>", methods=["GET"])
def status(task_id):
    try:
        task = celery.AsyncResult(task_id)
        state = task.state
    except Exception as e:
        return jsonify({
            "status": "failed",
            "stage": 1,
            "stage_name": STAGE_NAMES[1],
            "flagged_clauses": [],
            "risk_report": "",
            "risk_level": None,
            "message": f"Could not look up task: {e}",
        }), 200

    if state == "PENDING":
        stage = 1
        response = {
            "status": "pending",
            "stage": stage,
            "stage_name": STAGE_NAMES[stage],
            "flagged_clauses": [],
            "risk_report": "",
            "risk_level": None,
        }
    elif state in ("STARTED", "PROGRESS", "RETRY"):
        # RETRY normalises like PROGRESS (worker is still trying).
        result = task.info if isinstance(task.info, dict) else {}
        stage = _infer_stage(result)
        response = {
            "status": "processing",
            "stage": stage,
            "stage_name": STAGE_NAMES[stage],
            "flagged_clauses": _normalise_flagged_clauses(result.get("flagged_clauses", [])),
            "risk_report": result.get("risk_report", "") if isinstance(result.get("risk_report", ""), str) else "",
            "risk_level": _extract_risk_level(result.get("risk_report", "")),
        }
        response.update(_passthrough_multirag(result))
    elif state == "SUCCESS":
        result = task.result if isinstance(task.result, dict) else {}
        flagged = _normalise_flagged_clauses(result.get("flagged_clauses", []))
        risk_report = result.get("risk_report", "")
        if not isinstance(risk_report, str):
            risk_report = ""
        risk_report_structured = result.get("risk_report_structured")
        if not isinstance(risk_report_structured, dict):
            risk_report_structured = None
        if (isinstance(risk_report_structured, dict)
                and risk_report_structured.get("overall_risk_level") not in (None, "UNKNOWN")):
            risk_level = risk_report_structured["overall_risk_level"]
        else:
            risk_level = _extract_risk_level(risk_report)
        response = {
            "status": "complete",
            "stage": 6,
            "stage_name": STAGE_NAMES[6],
            "flagged_clauses": flagged,
            "risk_report": risk_report,
            "risk_report_structured": risk_report_structured,
            "risk_level": risk_level,
            "total_chunks": result.get("total_chunks"),
            "loan_stats": result.get("loan_stats"),
            "stress_analysis": result.get("stress_analysis"),
            "filename": result.get("filename", ""),
        }
        response.update(_passthrough_multirag(result))
    elif state in ("FAILURE", "REVOKED"):
        # REVOKED normalises like FAILURE (task will never complete).
        info = task.info
        if isinstance(info, Exception):
            message = str(info)
        elif isinstance(info, dict):
            message = info.get("message", str(info))
        elif info:
            message = str(info)
        else:
            message = "Task was revoked." if state == "REVOKED" else "Task failed."
        response = {
            "status": "failed",
            "stage": 1,
            "stage_name": STAGE_NAMES[1],
            "flagged_clauses": [],
            "risk_report": "",
            "risk_level": None,
            "message": message,
        }
    else:
        # Unknown custom states (e.g. future Celery states) → processing.
        result = task.info if isinstance(task.info, dict) else {}
        response = {
            "status": "processing",
            "stage": 1,
            "stage_name": STAGE_NAMES[1],
            "flagged_clauses": [],
            "risk_report": "",
            "risk_level": None,
        }
        response.update(_passthrough_multirag(result))

    return jsonify(response)


# ---------------------------------------------------------------------------
# Loan stats — public endpoint used by dashboard sidebar
# ---------------------------------------------------------------------------

@app.route("/loan_stats", methods=["GET"])
def loan_stats_proxy():
    """Proxy to MCP /loan_stats so the frontend only talks to Flask."""
    mcp_url = os.environ.get("MCP_SERVER_URL", "http://mcp_server:6000").rstrip("/")
    try:
        r = http_requests.get(f"{mcp_url}/loan_stats", timeout=5)
    except http_requests.exceptions.Timeout:
        return jsonify({"error": "MCP server timed out. Please try again."}), 504
    except http_requests.exceptions.ConnectionError:
        return jsonify({"error": "MCP server unavailable. Please try again later."}), 503
    except Exception as e:
        return jsonify({"error": str(e)}), 502
    try:
        body = r.json()
    except ValueError:
        return jsonify({"error": "MCP returned a non-JSON response"}), 502
    if not isinstance(body, dict):
        return jsonify({"error": "MCP returned an unexpected response"}), 502
    return jsonify(body), r.status_code


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
