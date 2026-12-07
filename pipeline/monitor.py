"""Live monitor dashboard — prints queue counts, tokens/min, heartbeats.

Usage:
    python pipeline/monitor.py                 # loop every 5s
    python pipeline/monitor.py --interval 2    # faster refresh
    python pipeline/monitor.py --once          # single snapshot
"""
from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from coordinator import stats  # noqa: E402

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "pipeline", "queue.db")


def snapshot() -> str:
    s = stats(DB_PATH)
    lines = []
    lines.append("=" * 68)
    lines.append(f"T={time.strftime('%H:%M:%S')}  queue={DB_PATH}")
    lines.append(f"TOTAL={s['total']} " + " ".join(
        f"{k}={s['by_status'].get(k, 0)}" for k in ("PENDING", "CLAIMED", "COMPLETED", "FAILED")))
    for dom in ("rbi_guidelines", "consumer_laws", "data_protection_laws", "bank_tnc_corpus"):
        m = s["by_domain_status"].get(dom, {})
        lines.append(f"  {dom:22s} P={m.get('PENDING',0):3d} C={m.get('CLAIMED',0):3d} "
                     f"D={m.get('COMPLETED',0):3d} F={m.get('FAILED',0):3d}")
    t = s["tokens"]
    lines.append(f"Tokens: prompt={t['prompt_tokens']} completion={t['completion_tokens']} total={t['total']}")
    hb = s.get("heartbeats", {})
    lines.append(f"Active worker heartbeats: {len(hb)}")
    for w, h in sorted(hb.items())[:16]:
        lines.append(f"  {w}: {h}")
    try:
        import glob
        roots = os.path.join(BASE_DIR, "data", "shards")
        for dom in ("rbi_guidelines", "consumer_laws", "data_protection_laws", "bank_tnc_corpus"):
            n = len(glob.glob(os.path.join(roots, dom, "shard_*.jsonl")))
            lines.append(f"  shards on disk [{dom}]: {n}")
    except Exception:
        pass
    lines.append("=" * 68)
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    prev_total = None
    prev_t = time.time()
    while True:
        print(snapshot(), flush=True)
        try:
            s = stats(DB_PATH)
            cur = s["tokens"]["total"]
            now = time.time()
            if prev_total is not None and now > prev_t:
                rate = (cur - prev_total) / max(1e-6, (now - prev_t)) * 60
                print(f"[Monitor] token rate: {rate:.1f} tokens/min", flush=True)
            prev_total, prev_t = cur, now
        except Exception:
            pass
        if args.once:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
