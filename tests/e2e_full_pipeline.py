"""Master E2E: register -> login -> JWT upload -> poll -> complete.

Exercises layers 1-7 through the real HTTP surface (what the browser does).
Run: python tests/e2e_full_pipeline.py [--pdf PATH] [--timeout 600]
Exit 0 only if task reaches `complete` with flagged_clauses + risk_report.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import requests

BASE = os.environ.get("API_BASE", "http://localhost:5000")
PDF_DEFAULT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "uploads", "BNPL_Car_Loan_Agreement_MITC.pdf")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", default=PDF_DEFAULT)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--email", default="e2e.master@test.local")
    args = ap.parse_args()

    s = requests.Session()
    # 1. register (409 tolerated -> login)
    r = s.post(f"{BASE}/auth/register",
               json={"name": "E2E Master", "email": args.email, "password": "testpass123"})
    print("register:", r.status_code)
    if r.status_code == 201:
        token = r.json()["token"]
    else:
        r = s.post(f"{BASE}/auth/login",
                   json={"email": args.email, "password": "testpass123"})
        print("login:", r.status_code, r.text[:200])
        assert r.status_code == 200, f"login failed: {r.text[:300]}"
        token = r.json()["token"]
    assert token, "no token"
    print("token: OK (%d chars)" % len(token))

    # 2. upload with financial profile
    headers = {"Authorization": f"Bearer {token}"}
    with open(args.pdf, "rb") as f:
        files = {"file": (os.path.basename(args.pdf), f, "application/pdf")}
        data = {"age": "28", "income": "45000", "loan_amount": "600000",
                "emi_amount": "18000", "tenure_months": "48",
                "credit_score": "680", "employment_type": "Salaried",
                "loan_type": "Car Loan"}
        r = s.post(f"{BASE}/upload", files=files, data=data, headers=headers,
                   timeout=60)
    print("upload:", r.status_code, r.text[:300])
    assert r.status_code == 202, f"upload failed: {r.text[:300]}"
    task_id = r.json()["task_id"]
    print("task_id:", task_id)

    # 3. poll
    deadline = time.time() + args.timeout
    last_stage = None
    while time.time() < deadline:
        r = s.get(f"{BASE}/status/{task_id}", timeout=30)
        body = r.json()
        stage = (body.get("stage"), body.get("stage_name"), body.get("status"))
        if stage != last_stage:
            print(f"poll: status={body.get('status')} stage={body.get('stage')} "
                  f"{body.get('stage_name')} flagged={len(body.get('flagged_clauses', []))}")
            last_stage = stage
        if body.get("status") in ("complete", "failed"):
            print("FINAL:", json.dumps({k: (v if not isinstance(v, str) or len(v) < 200 else v[:200] + "...")
                                        for k, v in body.items() if k != "risk_report"}, indent=2)[:3000])
            ok = (body.get("status") == "complete"
                  and body.get("flagged_clauses")
                  and body.get("risk_report"))
            print("E2E_RESULT:", "PASS" if ok else "FAIL")
            for extra in ("multi_rag_audit", "multi_rag_stress", "redressal_brief",
                          "stress_analysis", "risk_report_structured"):
                print(f"  {extra}: {'present' if body.get(extra) else 'MISSING'}")
            return 0 if ok else 1
        time.sleep(8)
    print("E2E_RESULT: TIMEOUT")
    return 2


if __name__ == "__main__":
    sys.exit(main())
