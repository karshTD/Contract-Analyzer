"""Autonomous terminal spawner (Windows) — reliable edition.

Spawns N worker terminals + 1 live monitor as VISIBLE powershell windows
via Start-Process (no wt.exe dependency), each logging to pipeline/logs/.
Falls back gracefully; every spawn method is reported.

Usage:
    python pipeline/spawn_terminals.py [--workers 8] [--python python] [--use-wt]
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "pipeline", "queue.db")
LOG_DIR = os.path.join(BASE_DIR, "pipeline", "logs")

PLAN = [
    ("w1", "rbi_guidelines"),
    ("w2", "rbi_guidelines"),
    ("w3", "consumer_laws"),
    ("w4", "consumer_laws"),
    ("w5", "data_protection_laws"),
    ("w6", "data_protection_laws"),
    ("w7", "bank_tnc_corpus"),
    ("w8", "bank_tnc_corpus"),
]


def spawn_visible(title: str, inner: str, log: str, use_wt: bool = False) -> str:
    os.makedirs(LOG_DIR, exist_ok=True)
    # tee output to log file AND console so the window shows live progress
    inner_logged = (
        f"$Host.UI.RawUI.WindowTitle = '{title}'; "
        f"{inner} 2>&1 | Tee-Object -FilePath '{log}'"
    )
    ps = shutil.which("powershell.exe") or "powershell.exe"
    if use_wt and shutil.which("wt.exe"):
        try:
            p = subprocess.Popen(
                ["wt.exe", "new-tab", "--title", title,
                 "powershell.exe", "-NoExit", "-Command", inner_logged])
            return f"wt.exe tab PID={p.pid}"
        except Exception as e:
            print(f"[Spawner] wt failed ({e}); using Start-Process")
    # Most reliable: independent visible window
    launcher = (f"Start-Process '{ps}' -ArgumentList @('-NoExit','-Command',"
                f"\"{inner_logged.replace(chr(34), chr(39))}\")")
    p = subprocess.Popen([ps, "-Command", launcher])
    return f"Start-Process launcher PID={p.pid}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--python", default="python")
    ap.add_argument("--use-wt", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(DB_PATH):
        print("[Spawner] queue.db missing — seeding...")
        subprocess.run([sys.executable,
                        os.path.join(BASE_DIR, "pipeline", "coordinator.py"), "--seed"],
                       check=False)
    os.makedirs(LOG_DIR, exist_ok=True)
    plan = PLAN[:args.workers]
    for wid, domain in plan:
        title = f"RAG-Worker-{wid} [{domain}]"
        inner = (f"cd '{BASE_DIR}'; "
                 f"{args.python} -u pipeline/worker.py --worker-id {wid} --domain {domain}")
        log = os.path.join(LOG_DIR, f"worker_{wid}.log")
        how = spawn_visible(title, inner, log, args.use_wt)
        print(f"[Spawner] launched {wid} ({domain}): {how} log={log}", flush=True)

    mtitle = "RAG-Monitor-LIVE"
    minner = f"cd '{BASE_DIR}'; {args.python} -u pipeline/monitor.py --interval 3"
    mlog = os.path.join(LOG_DIR, "monitor.log")
    mhow = spawn_visible(mtitle, minner, mlog, args.use_wt)
    print(f"[Spawner] launched monitor: {mhow} log={mlog}", flush=True)
    print(f"[Spawner] Done: {len(plan)} workers + 1 monitor.", flush=True)


if __name__ == "__main__":
    main()
