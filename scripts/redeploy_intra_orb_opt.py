#!/usr/bin/env python3
"""Redeploy optimize_intra_orb.py to AWS primary and optionally restart."""
from __future__ import annotations

import base64
import gzip
import json
import os
import subprocess
import sys
import time

REGION = "eu-north-1"
INSTANCE = "i-0f00fae4968e466e1"
TEMP = os.environ.get("TEMP") or os.environ.get("TMP")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "optimize_intra_orb.py")


def send(commands: list[str], timeout: int = 120) -> str:
    path = os.path.join(TEMP, "ssm-redeploy-opt.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"commands": commands}, f)
    r = subprocess.run(
        [
            "aws", "ssm", "send-command",
            "--region", REGION,
            "--instance-ids", INSTANCE,
            "--document-name", "AWS-RunShellScript",
            "--parameters", f"file://{path}",
            "--timeout-seconds", str(timeout),
            "--query", "Command.CommandId",
            "--output", "text",
        ],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise SystemExit(r.stderr or r.stdout)
    return r.stdout.strip()


def wait(cid: str, seconds: float = 120.0) -> dict:
    deadline = time.time() + seconds
    last = {}
    while time.time() < deadline:
        r = subprocess.run(
            [
                "aws", "ssm", "get-command-invocation",
                "--region", REGION,
                "--command-id", cid,
                "--instance-id", INSTANCE,
                "--output", "json",
            ],
            capture_output=True,
        )
        try:
            last = json.loads(r.stdout.decode("utf-8", "replace"))
        except Exception:
            time.sleep(2)
            continue
        if last.get("Status") in ("Success", "Failed", "Cancelled", "TimedOut"):
            return last
        time.sleep(2)
    return last


def show(d: dict) -> None:
    print("Status", d.get("Status"), "code", d.get("ResponseCode"))
    print((d.get("StandardOutputContent") or "").encode("ascii", "replace").decode())
    err = (d.get("StandardErrorContent") or "").encode("ascii", "replace").decode()
    if err.strip():
        print("ERR", err[:2000])


def redeploy() -> None:
    raw = open(SCRIPT, "rb").read()
    b64 = base64.b64encode(gzip.compress(raw)).decode("ascii")
    parts = [b64[i : i + 3500] for i in range(0, len(b64), 3500)]
    cmds = ["rm -f /tmp/opt_orb.b64 /tmp/optimize_intra_orb.py.gz /tmp/optimize_intra_orb.py"]
    for i, p in enumerate(parts):
        op = ">" if i == 0 else ">>"
        cmds.append(f"printf '%s' '{p}' {op} /tmp/opt_orb.b64")
    cmds += [
        "base64 -d /tmp/opt_orb.b64 > /tmp/optimize_intra_orb.py.gz",
        "gunzip -f /tmp/optimize_intra_orb.py.gz",
        "wc -c /tmp/optimize_intra_orb.py",
        "docker cp /tmp/optimize_intra_orb.py trading-strategy-engine:/tmp/optimize_intra_orb.py",
        "docker exec trading-strategy-engine python -c \"import ast; ast.parse(open('/tmp/optimize_intra_orb.py').read()); print('SYNTAX_OK')\"",
    ]
    cid = send(cmds, timeout=120)
    print("CID", cid)
    show(wait(cid, 130))


def coverage() -> None:
    # Write a tiny coverage checker into the container via printf lines
    py = (
        "from datetime import date,timedelta\n"
        "from trading_shared.db.session import SessionLocal\n"
        "from trading_shared.backtest.data_loader import BacktestDataLoader\n"
        "from trading_shared.strategies.intraday_desk.stock_picker import default_universe\n"
        "db=SessionLocal(); loader=BacktestDataLoader(db)\n"
        "to_date=date.today(); from_date=to_date-timedelta(days=365)\n"
        "ok=sparse=0\n"
        "for sym in default_universe():\n"
        "  token, resolved = loader.resolve_token(sym, None)\n"
        "  n=len(loader._load_from_db(token,'5m',from_date.isoformat(),to_date.isoformat()))\n"
        "  if n>=10000:\n"
        "    ok+=1\n"
        "  else:\n"
        "    sparse+=1\n"
        "    print('sparse', resolved, n)\n"
        "print('OK_FULL', ok, 'SPARSE', sparse)\n"
        "db.close()\n"
    )
    b64 = base64.b64encode(py.encode()).decode("ascii")
    cmds = [
        f"printf '%s' '{b64}' | base64 -d > /tmp/check_cov.py",
        "docker cp /tmp/check_cov.py trading-strategy-engine:/tmp/check_cov.py",
        "docker exec trading-strategy-engine python /tmp/check_cov.py",
    ]
    cid = send(cmds, timeout=180)
    print("CID", cid)
    show(wait(cid, 200))


def start(use_db_only: bool = False) -> None:
    force = "0" if use_db_only else "1"
    db_only = "1" if use_db_only else "0"
    cmds = [
        "cat > /tmp/run_intra_orb_1y.sh << 'EOS'\n"
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        f"exec docker exec trading-strategy-engine env \\\n"
        f"  BACKTEST_DAYS=365 BACKTEST_USER_ID=1 FORCE_RELOAD={force} USE_DB_ONLY={db_only} PERSIST_CANDLES=1 \\\n"
        "  CANDLE_CACHE=/tmp/intra_orb_frames_1y.pkl \\\n"
        "  REPORT_PATH=/tmp/optimize_intra_orb_1y_report.json \\\n"
        "  CHUNK_DAYS=5 CHUNK_DELAY=0.5 SYMBOL_PAUSE=5 RATE_LIMIT_SLEEP=70 \\\n"
        "  PYTHONUNBUFFERED=1 \\\n"
        "  python -u /tmp/optimize_intra_orb.py\n"
        "EOS",
        "chmod +x /tmp/run_intra_orb_1y.sh",
        # kill prior
        "pkill -f 'python -u /tmp/optimize_intra_orb.py' 2>/dev/null || true",
        "pkill -f run_intra_orb_1y 2>/dev/null || true",
        "sleep 2",
        "rm -f /tmp/intra_orb_1y_opt_host.log",
        "nohup /tmp/run_intra_orb_1y.sh > /tmp/intra_orb_1y_opt_host.log 2>&1 & echo HOST_PID=$!",
        "sleep 10",
        "ps aux | grep optimize_intra_orb | grep -v grep || echo NO_OPTIMIZE",
        "tr -cd '\\11\\12\\15\\40-\\176' < /tmp/intra_orb_1y_opt_host.log | tail -c 2000",
    ]
    cid = send(cmds, timeout=90)
    print("CID", cid)
    show(wait(cid, 100))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "redeploy"
    if cmd == "redeploy":
        redeploy()
    elif cmd == "coverage":
        coverage()
    elif cmd == "start":
        start(use_db_only=False)
    elif cmd == "start_db":
        start(use_db_only=True)
    else:
        raise SystemExit(cmd)
