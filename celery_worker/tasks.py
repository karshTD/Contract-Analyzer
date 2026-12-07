from celery import Celery
import os

BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://localhost:6379/0")
RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", "redis://localhost:6379/0")

celery = Celery("tasks", broker=BROKER_URL, backend=RESULT_BACKEND)


# FAISS lives at /app/faiss_data inside the container (compose mounts
# ./faiss_data there). Fall back to sibling paths so local runs and
# mis-mounted containers degrade gracefully instead of crashing.
_FAISS_CANDIDATES = [
    os.environ.get("FAISS_DIR", "/app/faiss_data"),
    "/app/faiss_data",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "faiss_data"),
    os.path.join(os.getcwd(), "faiss_data"),
]


def load_rag():
    import faiss
    import pickle
    for base in _FAISS_CANDIDATES:
        if not base:
            continue
        index_path = os.path.join(base, "faiss_index.bin")
        metadata_path = os.path.join(base, "faiss_metadata.pkl")
        if os.path.exists(index_path) and os.path.exists(metadata_path):
            try:
                index = faiss.read_index(index_path)
                with open(metadata_path, "rb") as f:
                    metadata = pickle.load(f)
                return index, metadata
            except Exception as e:
                # Corrupt index must not kill the task — skip RAG instead.
                print(f"[Worker] FAISS load failed at {base} ({e}); skipping RAG.")
                return None, None
    return None, None


def _safe_float(value, default):
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (ValueError, TypeError):
        return default


def _safe_int(value, default):
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (ValueError, TypeError):
        return default


def _build_mcp_payload(profile: dict) -> dict:
    """
    Translate the frontend financial profile into the exact field names
    the MCP server's RandomForest model expects.

    Frontend sends:  age, income, loan_amount, emi_amount, tenure_months,
                     credit_score, employment_type, loan_type
    MCP expects:     age, monthly_income, loan_amount, interest_rate,
                     tenure_years, monthly_emi, dependents, credit_score,
                     employment_type (lowercase: salaried / business)
    """
    # Map employment type string to what the MCP model understands
    emp_raw = str(profile.get("employment_type", "Salaried") or "Salaried").lower()
    if "self" in emp_raw:
        emp_mapped = "business"   # closest match for Self-Employed
    elif "business" in emp_raw:
        emp_mapped = "business"
    else:
        emp_mapped = "salaried"

    # Coerce: direct task calls may pass numeric strings (or None) where
    # the Flask layer would already have produced ints/floats.
    tenure_months = _safe_float(profile.get("tenure_months", 60), 60)
    tenure_years = round(tenure_months / 12, 2)

    return {
        "age":             _safe_int(profile.get("age", 35), 35),
        "monthly_income":  _safe_float(profile.get("income", 50000), 50000),
        "loan_amount":     _safe_float(profile.get("loan_amount", 500000), 500000),
        "interest_rate":   _safe_float(profile.get("interest_rate", 10.0), 10.0),
        "tenure_years":    tenure_years,
        "monthly_emi":     _safe_float(profile.get("emi_amount", 11000), 11000),
        "dependents":      _safe_int(profile.get("dependents", 1), 1),
        "credit_score":    _safe_int(profile.get("credit_score", 700), 700),
        "employment_type": emp_mapped,
    }


def generate_risk_report(filename, chunks, flagged_clauses, stress_analysis,
                          loan_stats, financial_profile,
                          multi_rag_audit=None, multi_rag_stress=None,
                          redressal_brief=None):
    """
    Layer 7 — AI Orchestrator
    Takes all pipeline outputs and generates a structured JSON risk report.
    Returns a tuple: (raw_text_str, parsed_dict_or_None)

    multi_rag_* args are optional additive context: when present the prompt
    MUST cite the 4-domain audit (RBI / consumer / data-protection / bank
    corpus), the combined deterministic+RF stress, and the negotiation /
    redressal brief — so the final report visibly shows Multi-RAG.
    """
    import json
    from groq import Groq

    client = Groq(api_key=os.environ.get("GROQ_API_KEY"))

    # ── Build context strings ───────────────────────────────────
    # .get() fallbacks: flagged clauses may arrive in either the legacy
    # RAG shape (contract_chunk/similar_complaint/similarity_score) or the
    # normalised API shape (clause/matched_complaint/score).
    def _clause_text(c):
        if isinstance(c, str):
            return c[:150]
        return str(c.get("contract_chunk", c.get("clause", "")))[:150]

    def _complaint_text(c):
        if isinstance(c, str):
            return ""
        return str(c.get("similar_complaint", c.get("matched_complaint", "")))[:150]

    def _clause_score(c):
        if isinstance(c, dict):
            try:
                return float(c.get("similarity_score", c.get("score", 0)))
            except (ValueError, TypeError):
                return 0.0
        return 0.0

    flagged_summary = "\n".join([
        f"- Clause: '{_clause_text(c)}'\n"
        f"  Similar complaint: '{_complaint_text(c)}'\n"
        f"  Issue type: {c.get('issue', '?') if isinstance(c, dict) else '?'} | Product: {c.get('product', '?') if isinstance(c, dict) else '?'}\n"
        f"  Similarity score: {_clause_score(c):.2f}"
        for c in (flagged_clauses or [])[:5]
    ])

    def _stress_line(s):
        if isinstance(s, str):
            return f"- {s[:100]}"
        if isinstance(s, dict):
            return (
                f"- Clause: '{str(s.get('clause', ''))[:100]}'\n"
                f"  Stress level: {s.get('stress_level', 'Unknown')} | "
                f"Probability: {s.get('stress_probability', 0)}"
            )
        return f"- {str(s)[:100]}"

    stress_summary = "\n".join([
        _stress_line(s) for s in (stress_analysis or [])
    ])

    high_stress_pct = loan_stats.get("high_stress_rate", 0) if isinstance(loan_stats, dict) else 0
    avg_emi_high    = loan_stats.get("avg_emi_high_stress", 0) if isinstance(loan_stats, dict) else 0
    avg_emi_low     = loan_stats.get("avg_emi_low_stress", 0) if isinstance(loan_stats, dict) else 0
    total_loans     = loan_stats.get("total_loans", 0) if isinstance(loan_stats, dict) else 0

    # ── Multi-RAG context (additive — never breaks legacy flow) ──
    # Normalise audit / stress / brief so the prompt always has something
    # concrete to cite and the structured JSON can echo it back.
    m_audit = multi_rag_audit if isinstance(multi_rag_audit, dict) else {}
    m_stress = multi_rag_stress if isinstance(multi_rag_stress, dict) else {}
    m_brief = redressal_brief if isinstance(redressal_brief, dict) else {}
    audit_clauses = m_audit.get("clauses", []) if isinstance(m_audit.get("clauses"), list) else []
    risk_feats = m_audit.get("contract_risk_features", {}) if isinstance(m_audit.get("contract_risk_features"), dict) else {}
    pred_count = risk_feats.get("predatory_clause_count", 0)
    max_sev = risk_feats.get("max_clause_severity", 0)
    penal_flag = risk_feats.get("penal_stacking_flag", 0)
    combined_level = m_stress.get("combined_stress_level", "UNKNOWN")
    combined_prob = m_stress.get("combined_stress_probability", 0)
    det_math = m_stress.get("deterministic_math", {}) if isinstance(m_stress.get("deterministic_math"), dict) else {}
    dti_ratio = det_math.get("dti_ratio", 0)
    theo_emi = det_math.get("theoretical_emi", 0)
    negoti_points = m_brief.get("negotiation_points", []) if isinstance(m_brief.get("negotiation_points"), list) else []
    esc_path = m_brief.get("escalation_path", []) if isinstance(m_brief.get("escalation_path"), list) else []
    market_note = m_brief.get("market_deviation_note", "")
    borrower_note = m_brief.get("borrower_note", "")
    # Short human-readable audit lines for the prompt (top 5 clauses max).
    multrag_lines = []
    for c in audit_clauses[:5]:
        if not isinstance(c, dict):
            continue
        txt = str(c.get("text", c.get("clause_text", "")))[:120].replace("\n", " ")
        flags = (c.get("signals", {}) or {}).get("flags", []) if isinstance(c.get("signals"), dict) else []
        bank_hits = (c.get("hits", {}) or {}).get("bank_tnc_corpus", []) if isinstance(c.get("hits"), dict) else []
        multrag_lines.append(f"- \"{txt}\" | signals={flags} | bank_corpus_hits={len(bank_hits)}")
    multrag_summary = "\n".join(multrag_lines) if multrag_lines else "Multi-RAG audit found no clause-level hits."
    negoti_summary = "\n".join([
        f"- {p.get('point', p.get('signal', '?'))}: {p.get('action', '')}"
        for p in negoti_points[:5] if isinstance(p, dict)
    ]) if negoti_points else "No negotiation points."
    esc_summary = "\n".join([f"- {s}" for s in esc_path[:3]]) if esc_path else ""

    # ── Compute derived metrics from the user's real numbers ────
    # Coerce: direct task invocations may pass numeric strings.
    profile = financial_profile if isinstance(financial_profile, dict) else {}
    income      = _safe_float(profile.get("income", 0), 0)
    emi         = _safe_float(profile.get("emi_amount", 0), 0)
    loan_amount = _safe_float(profile.get("loan_amount", 0), 0)
    credit_score = _safe_int(profile.get("credit_score", 0), 0)
    tenure_months = _safe_float(profile.get("tenure_months", 0), 0)
    employment  = profile.get("employment_type", "Unknown")
    loan_type   = profile.get("loan_type", "Unknown")
    age         = _safe_int(profile.get("age", 0), 0)

    emi_ratio = round((emi / income * 100), 1) if income > 0 else 0
    emi_ratio_label = (
        "high (financially stressed)" if emi_ratio > 50
        else "moderate (watch carefully)" if emi_ratio > 35
        else "healthy"
    )

    # Personal stress result (first clause result, if available)
    if isinstance(stress_analysis, list) and stress_analysis:
        first = stress_analysis[0]
        if isinstance(first, dict):
            personal_stress_level = first.get("stress_level", "Unknown")
            personal_stress_prob = first.get("stress_probability", 0)
        else:
            personal_stress_level, personal_stress_prob = str(first), 0
    else:
        personal_stress_level, personal_stress_prob = "Unknown", 0

    # ── Prompts ──────────────────────────────────────────────────
    system_prompt = (
        "You are a senior financial contract risk analyst specialising in Indian loan agreements. "
        "You help ordinary borrowers understand their rights under the RBI Guidelines on Fair Practices Code, "
        "the Consumer Protection Act 2019, the Digital Personal Data Protection Act 2023, and the SARFAESI Act. "
        "You ALWAYS ground legal findings in the provided Multi-RAG retrieval evidence (RBI guidelines, consumer laws, "
        "data-protection laws, bank T&C market corpus) — cite clause signals and market comparisons explicitly. "
        "Respond ONLY with valid JSON — no markdown fences, no backticks, no preamble, no explanation outside the JSON object. "
        "Currency is always Indian Rupees (₹). Use Indian legal references, not American ones. "
        "Make every analysis SPECIFIC to this borrower's actual numbers — mention their EMI, income, credit score, and stress probability directly."
    )

    user_prompt = f"""Analyze this Indian loan contract for a specific borrower and return a personalized JSON risk report.

CONTRACT FILE: {filename}
TOTAL CLAUSES ANALYZED: {len(chunks)}

BORROWER PROFILE:
- Age: {age} | Employment: {employment} | Loan Type: {loan_type}
- Monthly Income: ₹{income:,.0f}
- Monthly EMI: ₹{emi:,.0f}
- EMI-to-Income Ratio: {emi_ratio}% — {emi_ratio_label}
- Loan Amount: ₹{loan_amount:,.0f}
- Tenure: {tenure_months} months ({round(tenure_months/12, 1)} years)
- Credit Score: {credit_score}
- ML Stress Prediction: {personal_stress_level} (probability: {personal_stress_prob})

FLAGGED CLAUSES (matched against {total_loans} historical complaints):
{flagged_summary if flagged_summary else "No flagged clauses found."}

POPULATION STRESS BENCHMARKS (from our loan database):
- High stress rate across all borrowers: {high_stress_pct}%
- Average EMI of high-stress borrowers: ₹{avg_emi_high}
- Average EMI of low-stress borrowers: ₹{avg_emi_low}

MULTI-RAG 4-DOMAIN AUDIT (deterministic retrieval — MUST be cited in the report):
- Audited clauses: {len(audit_clauses)} | Predatory-style market matches: {pred_count} | Max severity: {max_sev} | Penal-stacking flag: {penal_flag}
{multrag_summary}

COMBINED FINANCIAL STRESS (deterministic maths + RandomForest):
- Combined level: {combined_level} (probability: {combined_prob}) | DTI: {dti_ratio} | Theoretical EMI: ₹{theo_emi}

REDRESSAL / NEGOTIATION BRIEF (from Multi-RAG):
{negoti_summary}
- Market note: {market_note}
- Borrower note: {borrower_note}
- Escalation: {esc_summary}

Return ONLY this JSON structure. Reference the borrower's ACTUAL numbers (income, EMI ratio, credit score, stress probability) AND the Multi-RAG evidence (audit signals, predatory matches, negotiation points) throughout — do not write generic advice:

{{
  "overall_risk_level": "HIGH" | "MEDIUM" | "LOW",
  "summary": "<one paragraph specifically about THIS borrower's risk — mention their ₹{emi:,.0f} EMI, {emi_ratio}% ratio, and {personal_stress_level} stress prediction>",
  "top_dangerous_clauses": [
    {{
      "title": "<short clause name>",
      "description": "<what this clause says in plain language>",
      "impact": "<why this is dangerous specifically for someone with a {emi_ratio}% EMI ratio and {credit_score} credit score>",
      "severity": "HIGH" | "MEDIUM" | "LOW"
    }}
  ],
  "financial_stress_assessment": {{
    "high_stress_percentage": {high_stress_pct},
    "high_stress_avg_emi": {avg_emi_high},
    "low_stress_avg_emi": {avg_emi_low},
    "personal_stress_level": "{personal_stress_level}",
    "personal_stress_probability": {personal_stress_prob},
    "emi_to_income_ratio": {emi_ratio},
    "interpretation": "<explain what {personal_stress_level} stress at {personal_stress_prob} probability means for this borrower with ₹{income:,.0f} income — compare their ₹{emi:,.0f} EMI against the ₹{avg_emi_high} average for high-stress borrowers>"
  }},
  "recommendations": [
    "<specific action for THIS borrower given their {emi_ratio}% EMI ratio>"
  ],
  "sections_to_negotiate": [
    {{
      "clause": "<clause name>",
      "action": "<specific negotiation action>"
    }}
  ],
  "borrower_rights": [
    "<specific right under Indian law (RBI guidelines / Consumer Protection Act 2019 / SARFAESI Act)>"
  ],
  "multi_rag_insights": {{
    "audited_clauses": {len(audit_clauses)},
    "predatory_market_matches": {pred_count},
    "max_clause_severity": {max_sev},
    "penal_stacking_flag": {penal_flag},
    "combined_stress_level": "{combined_level}",
    "combined_stress_probability": {combined_prob},
    "dti_ratio": {dti_ratio},
    "theoretical_emi": {theo_emi},
    "market_note": "{market_note}",
    "borrower_note": "{borrower_note}"
  }},
  "legal_grounds": [
    "<RBI guideline / consumer-law / data-protection ground retrieved by Multi-RAG with clause signal>"
  ],
  "negotiation_brief": [
    "<concrete negotiation point from the Multi-RAG brief>"
  ]
}}"""

    response = client.chat.completions.create(
        model=os.environ.get("GROQ_MODEL", "llama-3.1-8b-instant"),
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user",   "content": user_prompt},
        ],
        temperature=0.2,
        max_tokens=2400,
    )

    raw_text = response.choices[0].message.content

    # ── Parse JSON; fall back gracefully on failure ─────────────
    try:
        raw_text = raw_text or ""
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("```", 2)[1]
            if cleaned.startswith("json"):
                cleaned = cleaned[4:]
            cleaned = cleaned.rsplit("```", 1)[0].strip()
        structured = json.loads(cleaned)
        if not isinstance(structured, dict):
            raise ValueError("Groq response was not a JSON object")
    except Exception as exc:
        # Broad catch: Groq may return None/empty text or malformed JSON;
        # the pipeline must still complete with a plain-text report.
        print(f"[Worker] JSON parse failed ({exc}); using plain text fallback.")
        structured = {
            "overall_risk_level": "UNKNOWN",
            "summary": raw_text or "Risk report generated as plain text.",
        }

    return raw_text, structured


@celery.task(name="tasks.process_document", bind=True)
def process_document(self, filepath: str, financial_profile: dict = None) -> dict:
    """
    Main analysis pipeline. Accepts an optional financial_profile dict
    with keys: age, income, loan_amount, emi_amount, tenure_months,
    credit_score, employment_type, loan_type.
    Falls back to safe defaults if not provided.
    """
    def _progress(meta_extra):
        # Best-effort stage updates so /status can show live progress.
        # Never allowed to break the pipeline itself.
        try:
            base = {"total_chunks": len(chunks), "total_elements": len(elements)}
            base.update(meta_extra or {})
            self.update_state(state="PROGRESS", meta=base)
        except Exception:
            pass

    if financial_profile is None:
        financial_profile = {}
    if not isinstance(financial_profile, dict):
        financial_profile = {}

    # Fill in any missing keys with defaults (coercing numeric strings).
    defaults = {
        "age": 35, "income": 50000, "loan_amount": 500000,
        "emi_amount": 11000, "tenure_months": 60,
        "credit_score": 700, "employment_type": "Salaried",
        "loan_type": "Personal Loan",
    }
    for k, v in defaults.items():
        if financial_profile.get(k) in (None, ""):
            financial_profile[k] = v
    for k in ("age", "tenure_months", "credit_score"):
        financial_profile[k] = _safe_int(financial_profile.get(k), defaults[k])
    for k in ("income", "loan_amount", "emi_amount"):
        financial_profile[k] = _safe_float(financial_profile.get(k), defaults[k])

    if not filepath or not os.path.exists(filepath):
        raise FileNotFoundError(f"Uploaded file not found: {filepath}")

    filename = os.path.basename(filepath)
    print(f"[Worker] Starting: {filename}")
    print(f"[Worker] Financial profile received: {financial_profile}")

    # ── Stage 1: Parse PDF ──────────────────────────────────────
    from unstructured.partition.pdf import partition_pdf
    elements = partition_pdf(filepath)
    raw_text = "\n".join([str(el) for el in elements if str(el).strip()])
    print(f"[Worker] Parsed {len(elements)} elements from PDF")
    _progress({})

    # ── Stage 2: Chunk with LangChain ──────────────────────────
    from langchain.text_splitter import RecursiveCharacterTextSplitter
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=500,
        chunk_overlap=50,
        separators=["\n\n", "\n", ".", " "]
    )
    # Scanned/image-only PDFs yield no text — keep one placeholder chunk
    # so embedding + Groq stages still run instead of crashing on [].
    chunks = splitter.split_text(raw_text) if raw_text.strip() else []
    if not chunks:
        chunks = [raw_text if raw_text.strip() else "(no extractable text found in PDF)"]
        print("[Worker] WARNING: no text extracted; using placeholder chunk.")
    print(f"[Worker] Split into {len(chunks)} chunks")
    _progress({})

    # ── Stage 3: Embed with HuggingFace ────────────────────────
    from sentence_transformers import SentenceTransformer
    embeddings = None
    try:
        model = SentenceTransformer("all-MiniLM-L6-v2")
        embeddings = model.encode(chunks, show_progress_bar=False)
        print(f"[Worker] Generated {len(embeddings)} embeddings")
    except Exception as e:
        # Model download failure / OOM: continue without RAG rather than
        # failing the whole task — Groq + MCP stages can still run.
        print(f"[Worker] Embedding failed ({e}); continuing without RAG.")
        embeddings = None
    _progress({})

    # ── Stage 4: RAG - Search similar complaints ────────────────
    print("[Worker] Running Stage 4: RAG Comparison")
    index, metadata = load_rag()
    rag_available = False
    flagged_clauses = []

    if (index is not None and metadata is not None
            and embeddings is not None and len(chunks) > 0):
        rag_available = True
        print("[Worker] FAISS index loaded. Searching for matches...")
        import numpy as np

        try:
            chunk_embeddings = np.array(embeddings).astype("float32")
            k = 5
            distances, indices = index.search(chunk_embeddings, k)
        except Exception as e:
            print(f"[Worker] FAISS search failed ({e}); skipping RAG.")
            index = None
            rag_available = False

    if rag_available and index is not None:
        n_meta = len(metadata) if isinstance(metadata, (list, tuple)) else 0
        try:
            ntotal = int(index.ntotal)
        except Exception:
            ntotal = n_meta
        seen_chunks = set()
        for i, chunk in enumerate(chunks):
            # Deduplicate: skip if this exact chunk text was already flagged
            chunk_key = chunk[:100]
            if chunk_key in seen_chunks:
                continue
            for j in range(k):
                try:
                    dist = float(distances[i][j])
                    idx = int(indices[i][j])
                except (IndexError, TypeError, ValueError):
                    continue
                # FAISS returns idx=-1 when fewer than k vectors exist;
                # metadata[-1] would silently match the WRONG complaint.
                if idx < 0 or idx >= n_meta or idx >= ntotal:
                    continue
                sim_score = 1.0 - (dist / 2.0)
                if sim_score > 0.3:
                    seen_chunks.add(chunk_key)
                    meta = metadata[idx] if isinstance(metadata[idx], dict) else {}
                    flagged_clauses.append({
                        "contract_chunk":   chunk,
                        "similar_complaint": str(meta.get("text", ""))[:300],
                        "product":          meta.get("product", "Unknown"),
                        "issue":            meta.get("issue", "Unknown"),
                        "similarity_score": float(sim_score),
                        "matched_complaint": str(meta.get("text", ""))[:300],
                    })
                    break   # one match per chunk is enough

        flagged_clauses.sort(key=lambda x: x.get("similarity_score", 0), reverse=True)
        flagged_clauses = flagged_clauses[:10]
        print(f"[Worker] Found {len(flagged_clauses)} flagged clauses.")
    else:
        print("[Worker] FAISS index not found. Skipping RAG.")
    _progress({"flagged_clauses": flagged_clauses})

    # ── Stage 5: MCP — Personalized Financial Stress Analysis ───
    import requests

    mcp_url = os.environ.get("MCP_SERVER_URL", "http://mcp_server:6000").rstrip("/")
    stress_results = []
    loan_stats = {}

    # Build the MCP payload from the real user profile
    mcp_payload = _build_mcp_payload(financial_profile)
    print(f"[Worker] MCP payload: {mcp_payload}")

    # loan_stats and predict_stress are INDEPENDENT calls: a failure in
    # one must not wipe out the other's result (previously a stress
    # failure reset loan_stats to {}).
    try:
        stats_response = requests.get(f"{mcp_url}/loan_stats", timeout=10)
        stats_response.raise_for_status()
        stats_data = stats_response.json()
        if isinstance(stats_data, dict) and "error" not in stats_data:
            loan_stats = stats_data
        else:
            print(f"[Worker] loan_stats returned error payload: {stats_data}")
    except Exception as e:
        print(f"[Worker] loan_stats unavailable: {e}")

    try:
        # Run one stress prediction with the user's real data,
        # then attach it to each of the top 3 flagged clauses for the report.
        stress_response = requests.post(
            f"{mcp_url}/predict_stress",
            json=mcp_payload,
            timeout=10,
        )
        stress_response.raise_for_status()
        stress_data = stress_response.json()
        if not isinstance(stress_data, dict):
            raise ValueError(f"Unexpected stress payload type: {type(stress_data)}")
        print(f"[Worker] Stress prediction result: {stress_data}")

        # Attach the same personal prediction to each top clause.
        # If RAG found nothing, still keep ONE contract-level entry so the
        # frontend Stress tab + Groq personal-stress fields are never empty.
        targets = flagged_clauses[:3] if flagged_clauses else [{"contract_chunk": (chunks[0] if chunks else filename)}]
        for clause in targets:
            chunk_text = clause.get("contract_chunk", "") if isinstance(clause, dict) else str(clause)
            stress_results.append({
                "clause":             str(chunk_text)[:100],
                "stress_level":       stress_data.get("stress_level", "Unknown"),
                "stress_probability": stress_data.get("stress_probability", 0),
                "risk_flag":          stress_data.get("risk_flag", False),
            })

        print(f"[Worker] MCP stress analysis complete: {stress_data.get('stress_level')}")

    except Exception as e:
        print(f"[Worker] MCP stress prediction unavailable: {e}")
    _progress({"flagged_clauses": flagged_clauses, "stress_analysis": stress_results})

    # ── Stage 5b: Multi-RAG audit / stress / redressal brief ─────
    # NON-INVASIVE: local import (worker boots even if helper is missing),
    # each call independently guarded — MCP downtime here must NEVER break
    # the legacy flow above or the Groq report below. Only ADDS new keys.
    multi_rag_audit = {"clauses": [], "contract_risk_features": {}}
    multi_rag_stress = {"combined_stress_level": "UNKNOWN"}
    redressal_brief = {"negotiation_points": []}
    try:
        try:
            from tasks_multirag import (  # local import: never fail worker startup
                audit_via_mcp,
                stress_via_mcp,
                brief_via_mcp,
            )
        except ModuleNotFoundError:
            # Forked worker sometimes lacks /app on sys.path even though
            # tasks.py itself loaded from there — add it and retry once.
            import sys as _sys
            for _p in ("/app", os.path.dirname(os.path.abspath(__file__)), os.getcwd()):
                if _p and _p not in _sys.path:
                    _sys.path.insert(0, _p)
            from tasks_multirag import (
                audit_via_mcp,
                stress_via_mcp,
                brief_via_mcp,
            )
        contract_text = (raw_text or "")[:12000]  # bound MCP payload size
        if contract_text.strip():
            try:
                audit_res = audit_via_mcp(contract_text)
                if isinstance(audit_res, dict) and "error" not in audit_res:
                    multi_rag_audit = audit_res
                else:
                    print(f"[Worker] multi-RAG audit fallback: {audit_res}")
            except Exception as e:
                print(f"[Worker] multi-RAG audit failed: {e}")
            try:
                risk_features = multi_rag_audit.get("contract_risk_features", {})
                if not isinstance(risk_features, dict):
                    risk_features = {}
                stress_res = stress_via_mcp(mcp_payload, risk_features)
                if isinstance(stress_res, dict) and "error" not in stress_res:
                    multi_rag_stress = stress_res
                else:
                    print(f"[Worker] multi-RAG stress fallback: {stress_res}")
            except Exception as e:
                print(f"[Worker] multi-RAG stress failed: {e}")
            try:
                brief_res = brief_via_mcp(multi_rag_audit, financial_profile)
                if isinstance(brief_res, dict) and "error" not in brief_res:
                    redressal_brief = brief_res
                else:
                    print(f"[Worker] redressal brief fallback: {brief_res}")
            except Exception as e:
                print(f"[Worker] redressal brief failed: {e}")
        else:
            print("[Worker] Skipping multi-RAG: empty contract text.")
    except ImportError as e:
        print(f"[Worker] tasks_multirag unavailable ({e}); skipping multi-RAG.")
    except Exception as e:
        print(f"[Worker] multi-RAG stage failed ({e}); continuing legacy flow.")
    _progress({
        "flagged_clauses": flagged_clauses,
        "stress_analysis": stress_results,
        "multi_rag_audit": multi_rag_audit,
        "multi_rag_stress": multi_rag_stress,
        "redressal_brief": redressal_brief,
    })

    # ── Stage 6: Generate AI Risk Report ───────────────────────
    print("[Worker] Running Stage 6: Generating AI risk report...")
    risk_report = ""
    risk_report_structured = None
    try:
        risk_report, risk_report_structured = generate_risk_report(
            filename=filename,
            chunks=chunks,
            flagged_clauses=flagged_clauses,
            stress_analysis=stress_results,
            loan_stats=loan_stats,
            financial_profile=financial_profile,
            multi_rag_audit=multi_rag_audit,
            multi_rag_stress=multi_rag_stress,
            redressal_brief=redressal_brief,
        )
        # Guarantee Multi-RAG visibility even if Groq omits the new keys:
        # echo the deterministic audit/stress/brief back into the structured
        # payload so the frontend can always render a Multi-RAG section.
        if isinstance(risk_report_structured, dict):
            try:
                risk_report_structured.setdefault("multi_rag_insights", {
                    "audited_clauses": len(multi_rag_audit.get("clauses", [])) if isinstance(multi_rag_audit, dict) else 0,
                    "predatory_market_matches": (multi_rag_audit.get("contract_risk_features", {}) or {}).get("predatory_clause_count", 0),
                    "max_clause_severity": (multi_rag_audit.get("contract_risk_features", {}) or {}).get("max_clause_severity", 0),
                    "penal_stacking_flag": (multi_rag_audit.get("contract_risk_features", {}) or {}).get("penal_stacking_flag", 0),
                    "combined_stress_level": multi_rag_stress.get("combined_stress_level", "UNKNOWN") if isinstance(multi_rag_stress, dict) else "UNKNOWN",
                    "combined_stress_probability": multi_rag_stress.get("combined_stress_probability", 0) if isinstance(multi_rag_stress, dict) else 0,
                    "dti_ratio": (multi_rag_stress.get("deterministic_math", {}) or {}).get("dti_ratio", 0) if isinstance(multi_rag_stress, dict) else 0,
                    "theoretical_emi": (multi_rag_stress.get("deterministic_math", {}) or {}).get("theoretical_emi", 0) if isinstance(multi_rag_stress, dict) else 0,
                    "market_note": redressal_brief.get("market_deviation_note", "") if isinstance(redressal_brief, dict) else "",
                    "borrower_note": redressal_brief.get("borrower_note", "") if isinstance(redressal_brief, dict) else "",
                })
                if "negotiation_brief" not in risk_report_structured:
                    nb = redressal_brief.get("negotiation_points", []) if isinstance(redressal_brief, dict) else []
                    if isinstance(nb, list) and nb:
                        risk_report_structured["negotiation_brief"] = [
                            f"{p.get('point', '')}: {p.get('action', '')}" if isinstance(p, dict) else str(p)
                            for p in nb[:5]
                        ]
            except Exception:
                pass
        print("[Worker] Risk report generated successfully")
    except Exception as e:
        print(f"[Worker] Risk report generation failed: {e}")
        risk_report = "Risk report generation failed. Please try again."
        try:
            _nb = redressal_brief.get("negotiation_points", []) if isinstance(redressal_brief, dict) else []
        except Exception:
            _nb = []
        risk_report_structured = {
            "overall_risk_level": "UNKNOWN",
            "summary": risk_report,
            "multi_rag_insights": {
                "audited_clauses": len(multi_rag_audit.get("clauses", [])) if isinstance(multi_rag_audit, dict) else 0,
                "predatory_market_matches": (multi_rag_audit.get("contract_risk_features", {}) or {}).get("predatory_clause_count", 0) if isinstance(multi_rag_audit, dict) else 0,
                "combined_stress_level": multi_rag_stress.get("combined_stress_level", "UNKNOWN") if isinstance(multi_rag_stress, dict) else "UNKNOWN",
            },
            "negotiation_brief": [
                f"{p.get('point', '')}: {p.get('action', '')}" if isinstance(p, dict) else str(p)
                for p in (_nb[:5] if isinstance(_nb, list) else [])
            ] if isinstance(_nb, list) and _nb else [],
        }

    # ── Return final result ────────────────────────────────────
    # NOTE: multi_rag_* / redressal_brief are ADDITIVE keys only — the
    # legacy keys above keep the exact shapes the Next.js frontend reads.
    return {
        "filename":              filename,
        "status":                "complete",
        "total_elements":        len(elements),
        "total_chunks":          len(chunks),
        "flagged_clauses":       flagged_clauses,
        "stress_analysis":       stress_results,
        "loan_stats":            loan_stats,
        "financial_profile":     financial_profile,
        "rag_available":         rag_available,
        "risk_report":           risk_report,
        "risk_report_structured": risk_report_structured,
        "multi_rag_audit":       multi_rag_audit,
        "multi_rag_stress":      multi_rag_stress,
        "redressal_brief":       redressal_brief,
        "message":               "Analysis complete.",
    }
