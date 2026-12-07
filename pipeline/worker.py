"""Parallel worker — claims ONE shard task at a time and writes ONLY to its
isolated shard file: data/shards/<domain>/shard_<shard_id>.jsonl

Hard constraints enforced:
  * SQLite WAL + busy_timeout=30000 + atomic BEGIN IMMEDIATE claim.
  * Worker NEVER edits shared app files (app.py, tasks.py, mcp_server/, frontend).
  * Regulatory text is paraphrased retrieval-test prose — NO invented RBI
    circular numbers or statute sections presented as verified law.
  * Bank adversarial clauses are tagged provenance=SYNTHETIC_ADVERSARIAL_CORPUS.

Usage (run in its own terminal window):
    python pipeline/worker.py --worker-id w1
    python pipeline/worker.py --worker-id w2 --domain bank_tnc_corpus
    python pipeline/worker.py --worker-id w3 --once
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sqlite3
import sys
import time
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "pipeline", "queue.db")
SHARD_ROOT = os.path.join(BASE_DIR, "data", "shards")

DOMAINS = ("rbi_guidelines", "consumer_laws", "data_protection_laws", "bank_tnc_corpus")

# ---------------------------------------------------------------------------
# SQLite helpers (WAL + atomic claim)
# ---------------------------------------------------------------------------

def connect(db_path: str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def claim_task(conn: sqlite3.Connection, worker_id: str, domain: str | None) -> dict | None:
    """Atomically claim one PENDING task. Returns task dict or None."""
    now = datetime.now(timezone.utc).isoformat()
    conn.execute("BEGIN IMMEDIATE;")
    try:
        if domain:
            row = conn.execute(
                "SELECT id, domain, shard_id, spec_json, attempts FROM tasks "
                "WHERE status='PENDING' AND domain=? ORDER BY priority ASC, shard_id ASC LIMIT 1",
                (domain,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT id, domain, shard_id, spec_json, attempts FROM tasks "
                "WHERE status='PENDING' ORDER BY priority ASC, domain ASC, shard_id ASC LIMIT 1"
            ).fetchone()
        if not row:
            conn.execute("COMMIT;")
            return None
        task_id, dom, shard_id, spec_json, attempts = row
        conn.execute(
            "UPDATE tasks SET status='CLAIMED', worker_id=?, attempts=?, heartbeat=?, updated_at=? WHERE id=?",
            (worker_id, (attempts or 0) + 1, now, now, task_id),
        )
        conn.execute("COMMIT;")
        spec = json.loads(spec_json or "{}")
        return {"id": task_id, "domain": dom, "shard_id": shard_id, "spec": spec}
    except Exception:
        try:
            conn.execute("ROLLBACK;")
        except Exception:
            pass
        raise


def mark_done(conn, task_id, prompt_tokens, completion_tokens):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE tasks SET status='COMPLETED', prompt_tokens=?, completion_tokens=?, "
        "heartbeat=?, updated_at=? WHERE id=?",
        (prompt_tokens, completion_tokens, now, now, task_id),
    )


def mark_failed(conn, task_id, err: str):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE tasks SET status='FAILED', error=?, heartbeat=?, updated_at=? WHERE id=?",
        (err[:2000], now, now, task_id),
    )


def heartbeat(conn, task_id, worker_id):
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE tasks SET heartbeat=?, worker_id=?, updated_at=? WHERE id=?",
        (now, worker_id, now, task_id),
    )


def estimate_tokens(text: str) -> int:
    return max(1, int(len(text) / 4))


# ---------------------------------------------------------------------------
# Deterministic corpus generators (seeded — same seed => same output)
# ---------------------------------------------------------------------------
DISCLAIMER_RBI = (
    "Retrieval-test paraphrase of publicly known regulatory themes for "
    "benchmarking only; consult the official RBI circular text for the authoritative wording."
)
DISCLAIMER_LAW = (
    "Retrieval-test summary of widely known statutory themes for benchmarking "
    "only; consult the official bare Act text for authoritative wording."
)


def _rng(seed: int) -> random.Random:
    return random.Random(seed)


def gen_rbi_docs(spec: dict) -> list[dict]:
    topic = spec.get("topic", "general")
    categories = spec.get("categories", ["RBI guideline"])
    n = int(spec.get("num_docs", 24))
    seed = int(spec.get("seed", 42))
    rng = _rng(seed)
    templates = [
        "Lenders must disclose {item} to the borrower before disbursal so the borrower can compare offers. {disc}",
        "The Key Fact Statement must present {item} in a standard format, including APR and all charges. {disc}",
        "Recovery agents must follow {item}; harassment, intimidation, or out-of-hours contact is not permitted. {disc}",
        "Penal charges for late payment must be {item}; they cannot be capitalised into the principal. {disc}",
        "Digital lending platforms must ensure {item}, with a cooling-off period for the borrower to exit. {disc}",
        "Floating-rate loans must disclose {item}, including benchmark, spread, and reset frequency. {disc}",
        "Borrowers must have access to {item} with defined turnaround times and escalation paths. {disc}",
        "Outsourced digital lending services must follow {item}, with funds flowing directly to the borrower. {disc}",
    ]
    items = categories + [
        "annual percentage rate (APR)", "key fact statement (KFS)", "cooling-off / look-up period",
        "direct loan disbursement to borrower account", "first delinquency classification",
        "penal charge schedule", "grievance redressal officer contact", "reset and spread revision notice",
        "credit card billing and closure rules", "recovery calling-hour limits",
    ]
    docs = []
    for i in range(n):
        t = rng.choice(templates)
        item = rng.choice(items)
        text = t.format(item=item, disc=DISCLAIMER_RBI)
        cat = rng.choice(categories)
        doc_id = f"rbi_guidelines__{spec.get('shard_id', 0):03d}__{i:04d}"
        docs.append({
            "doc_id": doc_id,
            "domain": "rbi_guidelines",
            "shard_id": spec.get("shard_id", 0),
            "text": f"[{topic} | {cat}] {text} Clause variant {i}: lenders should document {item} and retain borrower acknowledgement.",
            "metadata": {
                "circular_or_rule_ref": f"topic:{topic} (paraphrase — see official RBI circular)",
                "category": cat,
                "topic": topic,
                "mandatory_disclosures": [item, "APR", "KFS"],
                "violation_triggers": ["missing KFS", "hidden penal charge", "no cooling-off disclosure"],
                "severity_weight": round(rng.uniform(0.5, 1.0), 2),
            },
            "provenance": "GROUNDED_PARAPHRASE_FOR_RETRIEVAL_TEST",
        })
    return docs


def gen_consumer_docs(spec: dict) -> list[dict]:
    topic = spec.get("topic", "general")
    categories = spec.get("categories", ["consumer law"])
    n = int(spec.get("num_docs", 24))
    seed = int(spec.get("seed", 43))
    rng = _rng(seed)
    templates = [
        "A contract term requiring {item} may be treated as an unfair contract term where it causes significant imbalance. {disc}",
        "Borrowers retain {item} under consumer protection principles, including the right to seek redressal. {disc}",
        "Consent obtained through {item} may vitiate free consent and affect enforceability. {disc}",
        "A clause imposing {item} must show reasonable compensation; extravagant sums risk being treated as penalty. {disc}",
        "Enforcement action requires {item}, and the borrower must have an opportunity to respond. {disc}",
        "Dispute resolution clauses mandating {item} should be checked for one-sided appointment power. {disc}",
        "Where a lender fails to disclose {item}, the borrower may raise deficiency of service. {disc}",
        "Redressal for {item} may lie before the consumer commission or the banking ombudsman channel. {disc}",
    ]
    items = categories + [
        "unilateral interest changes", "forced arbitration with lender-appointed arbitrator",
        "blanket consent for data sharing", "excessive prepayment penalty", "cross-collateralisation",
        "unilateral jurisdiction transfer", "waiver of statutory remedy", "unexplained penal interest",
    ]
    red_flags = ["unilateral variation", "forced arbitration", "penal interest", "data overreach",
                 "foreclosure trap", "jurisdiction lock", "bundled insurance"]
    statutes = ["CPA 2019 (themes)", "Indian Contract Act 1872 (themes)", "SARFAESI Act (themes)"]
    remedies = ["consumer commission complaint", "ombudsman escalation", "civil remedy for damages",
                "regulatory grievance", "negotiated amendment"]
    docs = []
    for i in range(n):
        item = rng.choice(items)
        text = rng.choice(templates).format(item=item, disc=DISCLAIMER_LAW)
        cat = rng.choice(categories)
        flag = rng.choice(red_flags)
        docs.append({
            "doc_id": f"consumer_laws__{spec.get('shard_id', 0):03d}__{i:04d}",
            "domain": "consumer_laws",
            "shard_id": spec.get("shard_id", 0),
            "text": f"[{topic} | {cat}] {text} Test scenario {i} links red flag '{flag}' to review of {item}.",
            "metadata": {
                "contract_red_flag": flag,
                "statute_or_rule": rng.choice(statutes) + " — thematic summary, see bare Act",
                "remedy_or_risk": rng.choice(remedies),
                "category": cat,
                "topic": topic,
                "severity_weight": round(rng.uniform(0.5, 1.0), 2),
            },
            "provenance": "GROUNDED_PARAPHRASE_FOR_RETRIEVAL_TEST",
        })
    return docs


def gen_dataprot_docs(spec: dict) -> list[dict]:
    topic = spec.get("topic", "general")
    categories = spec.get("categories", ["privacy"])
    n = int(spec.get("num_docs", 20))
    seed = int(spec.get("seed", 44))
    rng = _rng(seed)
    templates = [
        "Collection of {item} requires clear notice and specific, informed consent that can be withdrawn. {disc}",
        "Lenders must limit use of {item} to the stated lending purpose and delete it when no longer needed. {disc}",
        "Borrowers hold {item}, including access, correction, erasure, and grievance redressal rights. {disc}",
        "A data fiduciary processing {item} must maintain reasonable security safeguards and report breaches. {disc}",
        "Account Aggregator flows involving {item} must use explicit consent artefacts and data minimisation. {disc}",
        "Lending apps must not demand {item}; collection of contacts, media, or continuous location is prohibited. {disc}",
    ]
    items = categories + [
        "contact lists and call logs", "media gallery access", "continuous location tracking",
        "device identifiers", "financial account statements", "biometric data",
        "consent artefact", "purpose limitation notice",
    ]
    docs = []
    for i in range(n):
        item = rng.choice(items)
        text = rng.choice(templates).format(item=item, disc=DISCLAIMER_LAW)
        docs.append({
            "doc_id": f"data_protection_laws__{spec.get('shard_id', 0):03d}__{i:04d}",
            "domain": "data_protection_laws",
            "shard_id": spec.get("shard_id", 0),
            "text": f"[{topic}] {text} Test case {i}: review clause access to {item} against minimisation.",
            "metadata": {
                "category": rng.choice(categories),
                "topic": topic,
                "data_type": item,
                "violation_triggers": ["contact scraping", "perpetual consent", "purpose creep", "no erasure path"],
                "severity_weight": round(rng.uniform(0.5, 1.0), 2),
            },
            "provenance": "GROUNDED_PARAPHRASE_FOR_RETRIEVAL_TEST",
        })
    return docs


INSTITUTIONS = ["HDFC Bank", "ICICI Bank", "SBI", "Axis Bank", "Kotak Mahindra Bank",
                "Bajaj Finance", "IDFC FIRST Bank"]
PRODUCTS = ["personal loan", "home loan", "auto loan", "credit card", "BNPL"]
CLAUSE_CATS = ["interest & APR", "foreclosure & prepayment", "penal charges", "auto-debit & bounce",
               "data & privacy", "arbitration & jurisdiction", "insurance bundling", "term variation"]


def gen_bank_docs(spec: dict) -> list[dict]:
    mode = spec.get("mode", "standard")
    n = int(spec.get("num_docs", 30))
    seed = int(spec.get("seed", 45))
    rng = _rng(seed + int(spec.get("shard_id", 0)) * 131)
    institution = spec.get("institution") or rng.choice(INSTITUTIONS)
    products = spec.get("product_mix", PRODUCTS)
    mutation = spec.get("mutation", "")

    standard = [
        "The {product} carries a {rate_type} interest rate benchmarked to {bench} plus a disclosed spread; the KFS shows the APR inclusive of all charges.",
        "Foreclosure of the {product} is permitted after {months} months with a disclosed charge of {fee}; no charge applies on floating-rate home loans per regulatory guidance themes.",
        "Late payment on the {product} attracts a disclosed penal charge of {fee} per instance, not capitalised into principal.",
        "EMI collection for the {product} uses NACH/standing instruction; bounce handling and charges are disclosed upfront.",
        "Data collected for the {product} is limited to underwriting needs; consent can be withdrawn and erasure requested via the grievance channel.",
        "Disputes under the {product} are subject to arbitration with a mutually agreed appointment process at a disclosed seat.",
        "Insurance bundled with the {product} is optional; the borrower may opt out without affecting approval.",
        "Any variation to {product} terms requires prior notice of {days} days, and the borrower may exit during the notice window.",
    ]
    adversarial = [
        "HIDDEN TRAP: the {product} bars any foreclosure for the first {months} months, then imposes {fee} plus 'unexpired interest' recovery — review lock-in economics before signing.",
        "SPREAD JUMP: the lender may unilaterally raise the spread on the {product} by up to 400 bps on 'internal review', resetting EMI without fresh consent — demand a spread cap.",
        "PENAL STACK: each {product} EMI delay triggers {fee} penal charge PLUS penal interest capitalised monthly and auto-debit re-attempt fees — compute stacked cost.",
        "DATA OVERREACH: the {product} consent authorises perpetual access to contacts, media, location, and device identifiers, shared with unnamed partners — restrict scope and retention.",
        "FORCED ARBITRATION: all {product} disputes go to a sole arbitrator appointed only by the lender, seated far from the borrower, with costs on the borrower — negotiate appointment parity.",
        "BUNDLED SALE: {product} disbursal is conditioned on purchasing insurance/investment products, with premium financed into the loan — decline bundling and ask for unbundled KFS.",
        "UNILATERAL VARIATION: the lender may amend any {product} term, fee, or rate on {days} days' website notice; continued use equals consent — require signed amendment.",
        "AUTO-DEBIT SWEEP: the lender may sweep any linked account for {product} dues and re-attempt debits daily, each attracting bounce fees — cap mandates and keep a separate EMI account.",
    ]
    pool = standard if mode == "standard" else adversarial
    is_pred = (mode == "adversarial")
    docs = []
    for i in range(n):
        t = rng.choice(pool)
        product = rng.choice(products)
        text = t.format(
            product=product,
            rate_type=rng.choice(["fixed", "floating"]),
            bench=rng.choice(["repo rate", "lender benchmark"]),
            months=rng.choice([6, 12, 24, 36]),
            fee=rng.choice(["2% of outstanding", "4% of outstanding", "Rs 500 per instance", "Rs 750 per bounce"]),
            days=rng.choice([7, 15, 30]),
        )
        cat = rng.choice(CLAUSE_CATS)
        tag_pool = {
            "interest & APR": ["spread_jump", "apr_opacity"],
            "foreclosure & prepayment": ["lock_in", "prepayment_trap"],
            "penal charges": ["penal_stacking", "capitalisation"],
            "auto-debit & bounce": ["sweep", "bounce_stacking"],
            "data & privacy": ["contact_scraping", "perpetual_consent"],
            "arbitration & jurisdiction": ["one_sided_arbitration", "cost_shifting"],
            "insurance bundling": ["forced_bundling"],
            "term variation": ["unilateral_variation"],
        }
        docs.append({
            "doc_id": f"bank_tnc_corpus__{spec.get('shard_id', 0):03d}__{i:04d}",
            "domain": "bank_tnc_corpus",
            "shard_id": spec.get("shard_id", 0),
            "text": f"[{institution} | {product} | {cat}] {text}",
            "metadata": {
                "institution": institution,
                "product_type": product,
                "clause_category": cat,
                "is_predatory": is_pred,
                "violation_tags": tag_pool.get(cat, ["review"]),
                "financial_impact_notes": (
                    f"Scenario {i}: model stacked cost of {cat} over remaining tenure; "
                    f"compare APR with and without the clause."
                    + (f" Mutation theme: {mutation}." if mutation else "")
                ),
                "severity_weight": round(rng.uniform(0.85, 1.0) if is_pred else rng.uniform(0.2, 0.6), 2),
            },
            "provenance": ("SYNTHETIC_ADVERSARIAL_CORPUS" if is_pred
                           else "SYNTHETIC_STANDARD_CORPUS"),
        })
    return docs


GENERATORS = {
    "rbi_guidelines": gen_rbi_docs,
    "consumer_laws": gen_consumer_docs,
    "data_protection_laws": gen_dataprot_docs,
    "bank_tnc_corpus": gen_bank_docs,
}


def process_task(task: dict) -> tuple[str, int, int]:
    domain = task["domain"]
    shard_id = task["shard_id"]
    spec = dict(task["spec"])
    spec.setdefault("shard_id", shard_id)
    gen = GENERATORS[domain]
    docs = gen(spec)

    out_dir = os.path.join(SHARD_ROOT, domain)
    os.makedirs(out_dir, exist_ok=True)
    final_path = os.path.join(out_dir, f"shard_{shard_id:03d}.jsonl")
    tmp_path = final_path + f".tmp-{os.getpid()}"

    prompt_repr = json.dumps(spec, sort_keys=True)
    prompt_tokens = estimate_tokens(prompt_repr)
    completion_tokens = 0
    with open(tmp_path, "w", encoding="utf-8") as f:
        for d in docs:
            line = json.dumps(d, ensure_ascii=False)
            f.write(line + "\n")
            completion_tokens += estimate_tokens(line)
    os.replace(tmp_path, final_path)
    return final_path, prompt_tokens, completion_tokens


def run_worker(worker_id: str, domain: str | None, once: bool,
               poll_interval: float, max_tasks: int | None, db_path: str = DB_PATH) -> int:
    conn = connect(db_path)
    done = 0
    empty_rounds = 0
    try:
        while True:
            task = claim_task(conn, worker_id, domain)
            if not task:
                if once:
                    print(f"[{worker_id}] No PENDING tasks — exiting.")
                    break
                empty_rounds += 1
                if empty_rounds >= 6:
                    print(f"[{worker_id}] Queue drained (6 empty polls) — exiting.")
                    break
                time.sleep(poll_interval)
                continue
            empty_rounds = 0
            print(f"[{worker_id}] CLAIMED {task['id']}")
            try:
                path, pt, ct = process_task(task)
                # optional Groq expansion could go here; deterministic path keeps tokens honest
                mark_done(conn, task["id"], pt, ct)
                done += 1
                print(f"[{worker_id}] COMPLETED {task['id']} -> {path} "
                      f"(prompt={pt} completion={ct})")
            except Exception as e:  # noqa: BLE001
                mark_failed(conn, task["id"], str(e))
                print(f"[{worker_id}] FAILED {task['id']}: {e}", file=sys.stderr)
            if max_tasks is not None and done >= max_tasks:
                break
            try:
                heartbeat(conn, task["id"], worker_id)
            except Exception:
                pass
    finally:
        conn.close()
    print(f"[{worker_id}] Done. Tasks completed this run: {done}")
    return done


def main() -> None:
    ap = argparse.ArgumentParser(description="Parallel shard worker (isolated writes only)")
    ap.add_argument("--worker-id", required=True)
    ap.add_argument("--domain", default=None, choices=list(DOMAINS) + [None])
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--poll-interval", type=float, default=2.0)
    ap.add_argument("--max-tasks", type=int, default=None)
    ap.add_argument("--db", default=DB_PATH)
    args = ap.parse_args()
    # ensure shard dirs exist (read-only-safe)
    for d in DOMAINS:
        os.makedirs(os.path.join(SHARD_ROOT, d), exist_ok=True)
    run_worker(args.worker_id, args.domain, args.once,
               args.poll_interval, args.max_tasks, args.db)


if __name__ == "__main__":
    main()
