"""Lead Orchestrator — coordinator for 4-domain sharded Multi-RAG build.

Creates and seeds pipeline/queue.db (SQLite WAL + busy_timeout) with
deterministic sharded tasks. Worker terminals claim tasks atomically and
write ONLY to their isolated shard files:
    data/shards/<domain>/shard_<shard_id>.jsonl

Usage:
    python pipeline/coordinator.py --seed            # create + seed 34 tasks
    python pipeline/coordinator.py --stats           # print queue counts
    python pipeline/coordinator.py --reset           # reset all to PENDING
    python pipeline/coordinator.py --reset-failed    # retry FAILED only
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "pipeline", "queue.db")

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    shard_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    worker_id TEXT DEFAULT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    spec_json TEXT NOT NULL DEFAULT '{}',
    attempts INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    heartbeat TEXT DEFAULT NULL,
    error TEXT DEFAULT NULL,
    UNIQUE(domain, shard_id)
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_domain ON tasks(domain);
"""

# ---------------------------------------------------------------------------
# Shard plan — 4 domains, 34 shards total (~864 docs)
# ---------------------------------------------------------------------------
DOMAIN_PLAN = {
    # --- RBI regulatory corpus: 8 shards x 24 docs = 192 ---
    "rbi_guidelines": [
        {"shard_id": 0, "topic": "fair_practices_code", "num_docs": 24,
         "categories": ["Fair Practices Code", "non-discrimination", "loan appraisal", "grievance disclosure"],
         "priority": 10},
        {"shard_id": 1, "topic": "digital_lending_kfs", "num_docs": 24,
         "categories": ["Digital Lending", "KFS", "APR disclosure", "cooling-off period", "disbursement rules"],
         "priority": 10},
        {"shard_id": 2, "topic": "penal_charges", "num_docs": 24,
         "categories": ["Penal charges vs penal interest", "no capitalisation", "disclosure"],
         "priority": 10},
        {"shard_id": 3, "topic": "cards_master_directions", "num_docs": 24,
         "categories": ["Credit card", "debit card", "billing", "unsolicited cards", "closure"],
         "priority": 20},
        {"shard_id": 4, "topic": "recovery_outsourcing", "num_docs": 24,
         "categories": ["Recovery agents", "outsourcing", "harassment norms", "calling hours"],
         "priority": 20},
        {"shard_id": 5, "topic": "interest_reset_spread", "num_docs": 24,
         "categories": ["Floating rate", "spread reset", "benchmark", "reset disclosure", "switch option"],
         "priority": 20},
        {"shard_id": 6, "topic": "grievance_ombudsman", "num_docs": 24,
         "categories": ["Grievance redressal", "Internal Ombudsman", "turnaround time"],
         "priority": 30},
        {"shard_id": 7, "topic": "lsp_dla_colending", "num_docs": 24,
         "categories": ["LSP", "DLA", "co-lending", "direct disbursement", "default loss guarantee"],
         "priority": 30},
    ],
    # --- Consumer / contract law corpus: 8 shards x 24 docs = 192 ---
    "consumer_laws": [
        {"shard_id": 0, "topic": "cpa_unfair_terms", "num_docs": 24,
         "categories": ["CPA 2019", "unfair contract", "unilateral change"], "priority": 10},
        {"shard_id": 1, "topic": "cpa_rights_practices", "num_docs": 24,
         "categories": ["CPA 2019", "consumer rights", "unfair trade practice", "deficiency"], "priority": 10},
        {"shard_id": 2, "topic": "undue_influence", "num_docs": 24,
         "categories": ["Indian Contract Act", "undue influence", "coercion", "free consent"], "priority": 20},
        {"shard_id": 3, "topic": "restraint_clauses", "num_docs": 24,
         "categories": ["Restraint of trade", "restraint of legal proceedings", "one-sided jurisdiction"],
         "priority": 20},
        {"shard_id": 4, "topic": "penalty_liquidated", "num_docs": 24,
         "categories": ["Section 74", "penalty vs liquidated damages", "reasonable compensation"],
         "priority": 20},
        {"shard_id": 5, "topic": "sarfaesi_notices", "num_docs": 24,
         "categories": ["SARFAESI", "demand notice", "possession notice", "borrower reply rights"],
         "priority": 30},
        {"shard_id": 6, "topic": "arbitration_clauses", "num_docs": 24,
         "categories": ["Unilateral arbitration", "arbitrator appointment", "seat and venue"],
         "priority": 30},
        {"shard_id": 7, "topic": "remedy_mapping", "num_docs": 24,
         "categories": ["Remedy mapping", "red_flag to statute to remedy"], "priority": 30},
    ],
    # --- Data protection corpus: 6 shards x 20 docs = 120 ---
    "data_protection_laws": [
        {"shard_id": 0, "topic": "dpdp_consent", "num_docs": 20,
         "categories": ["DPDP Act", "valid consent", "notice", "withdrawal"], "priority": 10},
        {"shard_id": 1, "topic": "purpose_retention", "num_docs": 20,
         "categories": ["Purpose limitation", "storage limitation", "erasure"], "priority": 10},
        {"shard_id": 2, "topic": "fiduciary_breach", "num_docs": 20,
         "categories": ["Data fiduciary duties", "breach notification", "grievance redressal"],
         "priority": 20},
        {"shard_id": 3, "topic": "spdi_itact", "num_docs": 20,
         "categories": ["IT Act", "SPDI rules", "reasonable security", "disclosure"],
         "priority": 20},
        {"shard_id": 4, "topic": "account_aggregator", "num_docs": 20,
         "categories": ["Account Aggregator", "consent artefact", "data minimisation", "FIU-FIP"],
         "priority": 30},
        {"shard_id": 5, "topic": "dla_data_bans", "num_docs": 20,
         "categories": ["Digital lending apps", "contact scraping ban", "location abuse", "device permission"],
         "priority": 30},
    ],
    # --- Bank T&C + adversarial corpus: 12 shards x 30 docs = 360 ---
    "bank_tnc_corpus": [
        {"shard_id": 0, "topic": "hdfc_bank", "num_docs": 30, "institution": "HDFC Bank",
         "product_mix": ["personal loan", "home loan", "auto loan", "credit card"], "mode": "standard",
         "priority": 10},
        {"shard_id": 1, "topic": "icici_bank", "num_docs": 30, "institution": "ICICI Bank",
         "product_mix": ["personal loan", "home loan", "auto loan", "credit card"], "mode": "standard",
         "priority": 10},
        {"shard_id": 2, "topic": "sbi", "num_docs": 30, "institution": "SBI",
         "product_mix": ["personal loan", "home loan", "auto loan", "credit card"], "mode": "standard",
         "priority": 10},
        {"shard_id": 3, "topic": "axis_bank", "num_docs": 30, "institution": "Axis Bank",
         "product_mix": ["personal loan", "home loan", "credit card", "BNPL"], "mode": "standard",
         "priority": 20},
        {"shard_id": 4, "topic": "kotak_bank", "num_docs": 30, "institution": "Kotak Mahindra Bank",
         "product_mix": ["personal loan", "home loan", "credit card", "BNPL"], "mode": "standard",
         "priority": 20},
        {"shard_id": 5, "topic": "bajaj_finance", "num_docs": 30, "institution": "Bajaj Finance",
         "product_mix": ["personal loan", "consumer durable loan", "BNPL", "credit card"], "mode": "standard",
         "priority": 20},
        {"shard_id": 6, "topic": "idfc_first", "num_docs": 30, "institution": "IDFC FIRST Bank",
         "product_mix": ["personal loan", "home loan", "credit card", "BNPL"], "mode": "standard",
         "priority": 20},
        # adversarial mutation shards — MUST be tagged SYNTHETIC_ADVERSARIAL_CORPUS
        {"shard_id": 7, "topic": "adv_foreclosure_traps", "num_docs": 30, "mode": "adversarial",
         "mutation": "hidden foreclosure / prepayment / lock-in traps", "priority": 40},
        {"shard_id": 8, "topic": "adv_spread_jumps", "num_docs": 30, "mode": "adversarial",
         "mutation": "unilateral spread / APR jumps on floating-rate loans", "priority": 40},
        {"shard_id": 9, "topic": "adv_autodebit_penalties", "num_docs": 30, "mode": "adversarial",
         "mutation": "aggressive auto-debit / bounce / penal-charge stacking", "priority": 40},
        {"shard_id": 10, "topic": "adv_data_overreach", "num_docs": 30, "mode": "adversarial",
         "mutation": "overbroad data permissions / contact scraping / perpetual consent", "priority": 40},
        {"shard_id": 11, "topic": "adv_arbitration_bundling", "num_docs": 30, "mode": "adversarial",
         "mutation": "forced arbitration + insurance bundling + unilateral variation", "priority": 40},
    ],
}


def connect(db_path: str = DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db(db_path: str = DB_PATH) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()
    print(f"[Coordinator] DB ready: {db_path} (WAL, busy_timeout=30000)")


def _stable_seed(domain: str, shard_id: int) -> int:
    """Deterministic seed (hashlib, NOT builtin hash() which is salted per
    process via PYTHONHASHSEED and would vary run to run)."""
    digest = hashlib.sha256(domain.encode("utf-8")).hexdigest()
    return 10_000 + shard_id * 991 + int(digest, 16) % 10_000


def seed(db_path: str = DB_PATH) -> int:
    init_db(db_path)
    conn = connect(db_path)
    now = datetime.now(timezone.utc).isoformat()
    count = 0
    try:
        for domain, shards in DOMAIN_PLAN.items():
            for s in shards:
                task_id = f"{domain}__shard_{s['shard_id']:03d}"
                spec = dict(s)
                spec["domain"] = domain
                spec["seed"] = _stable_seed(domain, s["shard_id"])
                conn.execute(
                    """INSERT OR IGNORE INTO tasks
                       (id, domain, shard_id, status, priority, spec_json, created_at, updated_at)
                       VALUES (?, ?, ?, 'PENDING', ?, ?, ?, ?)""",
                    (task_id, domain, s["shard_id"], s.get("priority", 100),
                     json.dumps(spec), now, now),
                )
                count += 1
        conn.execute("UPDATE tasks SET status='PENDING', worker_id=NULL, error=NULL, updated_at=?", (now,))
    finally:
        conn.close()
    print(f"[Coordinator] Seeded {count} tasks across {len(DOMAIN_PLAN)} domains.")
    return count


def stats(db_path: str = DB_PATH) -> dict:
    conn = connect(db_path)
    try:
        out: dict = {"total": 0, "by_status": {}, "by_domain_status": {}, "tokens": {}}
        for (st, n) in conn.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status"):
            out["by_status"][st] = n
            out["total"] += n
        for (dom, st, n) in conn.execute("SELECT domain, status, COUNT(*) FROM tasks GROUP BY domain, status"):
            out["by_domain_status"].setdefault(dom, {})[st] = n
        row = conn.execute(
            "SELECT COALESCE(SUM(prompt_tokens),0), COALESCE(SUM(completion_tokens),0) FROM tasks"
        ).fetchone()
        out["tokens"] = {"prompt_tokens": row[0], "completion_tokens": row[1],
                         "total": row[0] + row[1]}
        try:
            beats = conn.execute(
                "SELECT worker_id, heartbeat FROM tasks WHERE heartbeat IS NOT NULL").fetchall()
            out["heartbeats"] = {w: h for w, h in beats if w}
        except Exception:
            out["heartbeats"] = {}
        return out
    finally:
        conn.close()


def print_stats(db_path: str = DB_PATH) -> None:
    s = stats(db_path)
    print("=" * 64)
    print(f"Queue: {db_path}")
    print(f"Total tasks: {s['total']}")
    for st in ("PENDING", "CLAIMED", "COMPLETED", "FAILED"):
        print(f"  {st:10s}: {s['by_status'].get(st, 0)}")
    print("Per-domain:")
    for dom, m in s["by_domain_status"].items():
        print(f"  {dom:22s}: {m}")
    t = s["tokens"]
    print(f"Tokens burned: prompt={t['prompt_tokens']} completion={t['completion_tokens']} total={t['total']}")
    print("=" * 64)


def reset(status_from=("COMPLETED", "FAILED", "CLAIMED"), db_path: str = DB_PATH) -> None:
    conn = connect(db_path)
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn.execute(
            f"UPDATE tasks SET status='PENDING', worker_id=NULL, error=NULL, updated_at=? "
            f"WHERE status IN ({','.join('?' * len(status_from))})",
            (now, *status_from),
        )
        print(f"[Coordinator] Reset {status_from} -> PENDING")
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Lead Orchestrator coordinator")
    ap.add_argument("--db", default=DB_PATH)
    ap.add_argument("--seed", action="store_true", help="create + seed queue")
    ap.add_argument("--stats", action="store_true", help="print queue stats")
    ap.add_argument("--reset", action="store_true", help="reset all non-pending to PENDING")
    ap.add_argument("--reset-failed", action="store_true", help="reset FAILED to PENDING")
    args = ap.parse_args()

    if args.seed:
        seed(args.db)
    if args.reset_failed:
        reset(("FAILED",), args.db)
    if args.reset:
        reset(("COMPLETED", "FAILED", "CLAIMED"), args.db)
    if args.stats or not (args.seed or args.reset or args.reset_failed):
        print_stats(args.db)


if __name__ == "__main__":
    main()
