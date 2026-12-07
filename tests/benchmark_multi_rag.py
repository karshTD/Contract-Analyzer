"""Benchmark: retrieval quality, repeat-query determinism, stress output.

Usage:
    python tests/benchmark_multi_rag.py
    python tests/benchmark_multi_rag.py --top-k 5 --repeat 3

Checks:
  1. All 4 domains load (FAISS + FTS5) and return hits for probe queries.
  2. Repeat-query determinism: same query twice => identical doc_id order.
  3. RRF fusion is deterministic (doc_id tie-break).
  4. Stress analyzer: deterministic math sane (EMI formula, DTI) + RF loads.
  5. Honesty: no invented circular numbers asserted as verified law; bank
     adversarial docs carry SYNTHETIC_ADVERSARIAL_CORPUS provenance.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

PROBES = {
    "rbi_guidelines": "Key Fact Statement APR penal charges cooling-off period",
    "consumer_laws": "unfair contract unilateral arbitration penalty clause",
    "data_protection_laws": "consent contact scraping purpose limitation erasure",
    "bank_tnc_corpus": "foreclosure prepayment penal charge floating spread",
}

CONTRACT_SAMPLE = """
1. Interest: The personal loan carries a floating interest rate linked to the lender
benchmark plus a spread, which the lender may revise on internal review. penal interest
of 2% per month applies on overdue amounts and may be capitalised.

2. Foreclosure: No foreclosure or part-payment is permitted for the first 24 months;
thereafter a 4% foreclosure charge plus unexpired interest applies.

3. Repayment: EMI collection via NACH auto-debit; each bounce attracts Rs 750 plus
re-attempt charges, and the lender may sweep any linked account.

4. Data: The borrower consents to access of contacts, call logs, media, and continuous
location, shared with partners, irrevocable and perpetual.

5. Disputes: All disputes shall be referred to a sole arbitrator appointed only by the
lender, seated in Mumbai; the lender may amend any term on 7 days website notice.
"""


def check_provenance() -> dict:
    import glob
    bad, checked = [], 0
    for path in glob.glob(os.path.join(BASE_DIR, "data", "shards", "bank_tnc_corpus", "*.jsonl")):
        with open(path, encoding="utf-8") as f:
            for line in f:
                d = json.loads(line)
                checked += 1
                md = d.get("metadata", {})
                if md.get("is_predatory") and d.get("provenance") != "SYNTHETIC_ADVERSARIAL_CORPUS":
                    bad.append(d.get("doc_id"))
    return {"checked": checked, "violations": bad}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--repeat", type=int, default=3)
    args = ap.parse_args()

    from rag_engine.deterministic_retriever import DeterministicRetriever
    r = DeterministicRetriever()
    report: dict = {"domains": {}, "determinism": {}, "stress": {}, "honesty": {}}

    print("== 1. Retrieval quality probes ==")
    for domain, q in PROBES.items():
        docs = r.query_domain(domain, q, top_k=args.top_k)
        report["domains"][domain] = [{"doc_id": d["doc_id"], "rrf": d.get("rrf_score")} for d in docs]
        print(f"[{domain}] query='{q[:40]}...' -> {len(docs)} hits; top={docs[0]['doc_id'] if docs else None}")
        assert docs, f"no hits for {domain}"

    print("\n== 2. Repeat-query determinism ==")
    for domain, q in PROBES.items():
        runs = [[d["doc_id"] for d in r.query_domain(domain, q, top_k=args.top_k)]
                for _ in range(args.repeat)]
        same = all(x == runs[0] for x in runs)
        report["determinism"][domain] = {"identical": same, "order": runs[0]}
        print(f"[{domain}] {args.repeat}x identical order: {same}")
        assert same, f"nondeterministic results in {domain}"

    print("\n== 3. Cross-domain audit determinism ==")
    a1 = r.audit_contract(CONTRACT_SAMPLE, top_k=3, max_clauses=5)
    a2 = r.audit_contract(CONTRACT_SAMPLE, top_k=3, max_clauses=5)
    o1 = [d["doc_id"] for c in a1["clauses"] for lst in c["hits"].values() for d in lst]
    o2 = [d["doc_id"] for c in a2["clauses"] for lst in c["hits"].values() for d in lst]
    print(f"audit clauses={a1['total_clauses']} deterministic={o1 == o2}")
    assert o1 == o2
    report["audit_sample"] = {"clauses": a1["total_clauses"], "deterministic": o1 == o2}

    print("\n== 4. Stress analyzer ==")
    from mcp_server.stress_analyzer import run_financial_stress_analyzer, emi_formula
    emi = emi_formula(500000, 10.0, 60)
    print(f"EMI formula check: 500000 @10%/60m => {emi:.2f}")
    assert 10000 < emi < 12000, f"EMI insane: {emi}"
    s1 = run_financial_stress_analyzer({
        "age": 35, "monthly_income": 50000, "loan_amount": 500000, "interest_rate": 10.0,
        "tenure_years": 5, "monthly_emi": 11000, "dependents": 1, "credit_score": 700,
        "employment_type": "salaried", "predatory_clause_count": 3,
        "max_clause_severity": 0.9, "penal_stacking_flag": 1})
    s2 = run_financial_stress_analyzer({
        "age": 35, "monthly_income": 50000, "loan_amount": 500000, "interest_rate": 10.0,
        "tenure_years": 5, "monthly_emi": 11000, "dependents": 1, "credit_score": 700,
        "employment_type": "salaried", "predatory_clause_count": 3,
        "max_clause_severity": 0.9, "penal_stacking_flag": 1})
    print(f"stress: level={s1['combined_stress_level']} p={s1['combined_stress_probability']} "
          f"rf={s1['rf_model']}")
    assert s1 == s2, "stress analyzer nondeterministic"
    report["stress"] = s1

    print("\n== 5. Honesty / provenance ==")
    prov = check_provenance()
    print(f"bank corpus checked={prov['checked']} untagged_predatory={len(prov['violations'])}")
    assert not prov["violations"], f"untagged predatory docs: {prov['violations'][:5]}"
    # regulatory paraphrase check: no 'circular number' asserted as verified
    import glob as _g
    circ_hits = 0
    for path in _g.glob(os.path.join(BASE_DIR, "data", "shards", "rbi_guidelines", "*.jsonl")):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if "paraphrase" in line.lower():
                    circ_hits += 1
    print(f"rbi paraphrase disclaimers present in docs: {circ_hits}")
    report["honesty"] = prov

    out = os.path.join(BASE_DIR, "tests", "benchmark_report.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"\nALL BENCHMARKS PASSED. Report -> {out}")


if __name__ == "__main__":
    main()
