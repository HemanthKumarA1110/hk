#!/usr/bin/env python3
"""SSM helpers for INTRA-ORB 1y optimization on AWS primary."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

REGION = "eu-north-1"
INSTANCE = "i-0f00fae4968e466e1"
TEMP = os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp"


def send(commands: list[str], timeout: int = 60) -> str:
    path = os.path.join(TEMP, "ssm-intra-orb-cmd.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"commands": commands}, f)
    r = subprocess.run(
        [
            "aws",
            "ssm",
            "send-command",
            "--region",
            REGION,
            "--instance-ids",
            INSTANCE,
            "--document-name",
            "AWS-RunShellScript",
            "--parameters",
            f"file://{path}",
            "--timeout-seconds",
            str(timeout),
            "--query",
            "Command.CommandId",
            "--output",
            "text",
        ],
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise SystemExit(f"send-command failed: {r.stderr or r.stdout}")
    return r.stdout.strip()


def wait(cid: str, seconds: float = 15.0) -> dict:
    deadline = time.time() + seconds
    last = {}
    while time.time() < deadline:
        r = subprocess.run(
            [
                "aws",
                "ssm",
                "get-command-invocation",
                "--region",
                REGION,
                "--command-id",
                cid,
                "--instance-id",
                INSTANCE,
                "--output",
                "json",
            ],
            capture_output=True,
        )
        text = r.stdout.decode("utf-8", "replace")
        try:
            last = json.loads(text)
        except Exception:
            time.sleep(2)
            continue
        st = last.get("Status")
        if st in ("Success", "Failed", "Cancelled", "TimedOut"):
            return last
        time.sleep(2)
    return last


def show(d: dict) -> None:
    print("Status", d.get("Status"), "code", d.get("ResponseCode"))
    out = (d.get("StandardOutputContent") or "").encode("ascii", "replace").decode()
    err = (d.get("StandardErrorContent") or "").encode("ascii", "replace").decode()
    print(out)
    if err.strip():
        print("ERR", err[:2000])


def start_host_nohup() -> None:
    cmds = [
        'docker inspect trading-strategy-engine --format "{{.State.Status}} OOM={{.State.OOMKilled}} restarts={{.RestartCount}}"',
        # wrapper on host
        "cat > /tmp/run_intra_orb_1y.sh << 'EOS'\n"
        "#!/bin/bash\n"
        "set -euo pipefail\n"
        "exec docker exec trading-strategy-engine env \\\n"
        "  BACKTEST_DAYS=365 BACKTEST_USER_ID=1 FORCE_RELOAD=1 PERSIST_CANDLES=1 \\\n"
        "  CANDLE_CACHE=/tmp/intra_orb_frames_1y.pkl \\\n"
        "  REPORT_PATH=/tmp/optimize_intra_orb_1y_report.json \\\n"
        "  CHUNK_DAYS=5 CHUNK_DELAY=0.5 SYMBOL_PAUSE=5 RATE_LIMIT_SLEEP=70 \\\n"
        "  PYTHONUNBUFFERED=1 \\\n"
        "  python -u /tmp/optimize_intra_orb.py\n"
        "EOS",
        "chmod +x /tmp/run_intra_orb_1y.sh",
        "rm -f /tmp/intra_orb_1y_opt_host.log",
        "nohup /tmp/run_intra_orb_1y.sh > /tmp/intra_orb_1y_opt_host.log 2>&1 & echo HOST_PID=$!",
        "sleep 12",
        "ps aux | grep run_intra_orb_1y | grep -v grep || echo NO_WRAPPER",
        "ps aux | grep optimize_intra_orb | grep -v grep || echo NO_OPTIMIZE_GREP",
        "wc -c /tmp/intra_orb_1y_opt_host.log",
        "tr -cd '\\11\\12\\15\\40-\\176' < /tmp/intra_orb_1y_opt_host.log | tail -c 2500",
    ]
    cid = send(cmds, timeout=90)
    print("CID", cid)
    show(wait(cid, 100))


def kill_old() -> None:
    cmds = [
        # Keep newest host docker-exec wrapper; kill older python optimizers if duplicates exist.
        "ps aux | grep optimize_intra_orb | grep -v grep || true",
        "PIDS=$(ps aux | grep 'python -u /tmp/optimize_intra_orb.py' | grep -v grep | awk '{print $2}')",
        "echo PIDS=$PIDS",
        # Do not kill if only one; if multiple, kill all then restart via start.
        "N=$(echo \"$PIDS\" | wc -w); echo COUNT=$N",
        "if [ \"$N\" -gt 1 ]; then kill $PIDS 2>/dev/null || true; sleep 2; echo KILLED_ALL; else echo KEEP_SINGLE; fi",
        "ps aux | grep optimize_intra_orb | grep -v grep || echo NO_OPTIMIZE",
        "ps aux | grep run_intra_orb_1y | grep -v grep || echo NO_WRAPPER",
    ]
    cid = send(cmds, timeout=60)
    print("CID", cid)
    show(wait(cid, 70))


def status() -> None:
    cmds = [
        "ps aux | grep run_intra_orb_1y | grep -v grep || echo NO_WRAPPER",
        "ps aux | grep optimize_intra_orb | grep -v grep || echo NO_OPTIMIZE",
        "wc -c /tmp/intra_orb_1y_opt_host.log 2>/dev/null || echo 0",
        "tr -cd '\\11\\12\\15\\40-\\176' < /tmp/intra_orb_1y_opt_host.log 2>/dev/null | tail -c 3000 || true",
        "docker exec trading-strategy-engine bash -lc 'ls -lh /tmp/intra_orb_frames_1y.pkl /tmp/optimize_intra_orb_1y_report.json 2>/dev/null || echo no_artifacts'",
    ]
    cid = send(cmds, timeout=60)
    print("CID", cid)
    show(wait(cid, 70))


def pull_report() -> None:
    cmds = [
        "docker cp trading-strategy-engine:/tmp/optimize_intra_orb_1y_report.json /tmp/optimize_intra_orb_1y_report.json",
        "wc -c /tmp/optimize_intra_orb_1y_report.json",
        "tr -cd '\\11\\12\\15\\40-\\176' < /tmp/optimize_intra_orb_1y_report.json | head -c 20000",
    ]
    cid = send(cmds, timeout=60)
    print("CID", cid)
    d = wait(cid, 70)
    show(d)
    out = d.get("StandardOutputContent") or ""
    # Save JSON body if present
    marker = out.find("{")
    if marker >= 0:
        local = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "docs",
            "INTRA_ORB_1Y_OPTIMIZATION_REPORT.json",
        )
        # Prefer S3-less: write from stdout after size line
        try:
            body = out[marker:]
            # may be truncated by SSM 24k limit — still save what we have
            path = os.path.join(TEMP, "optimize_intra_orb_1y_report_partial.json")
            open(path, "w", encoding="utf-8").write(body)
            print("Wrote partial", path, "bytes", len(body))
        except Exception as exc:
            print("save warn", exc)


def diagnose() -> None:
    cmds = [
        'docker inspect trading-strategy-engine --format "status={{.State.Status}} oom={{.State.OOMKilled}} restarts={{.RestartCount}}"',
        "dmesg -T 2>/dev/null | tail -n 30 | tr -cd '\\11\\12\\15\\40-\\176' || true",
        "wc -c /tmp/intra_orb_1y_opt_host.log",
        "tr -cd '\\11\\12\\15\\40-\\176' < /tmp/intra_orb_1y_opt_host.log | tail -c 4000",
        "docker exec trading-strategy-engine bash -lc 'ls -lh /tmp/intra_orb_frames_1y.pkl 2>/dev/null || echo no_pkl; free -m | head -3'",
        # count how many symbols now have good DB coverage
        "docker exec trading-strategy-engine python - <<'PY'\n"
        "from datetime import date, timedelta\n"
        "from trading_shared.db.session import SessionLocal\n"
        "from trading_shared.backtest.data_loader import BacktestDataLoader\n"
        "from trading_shared.strategies.intraday_desk.stock_picker import default_universe\n"
        "db=SessionLocal(); loader=BacktestDataLoader(db)\n"
        "to_date=date.today(); from_date=to_date-timedelta(days=365)\n"
        "ok=sparse=0\n"
        "for sym in default_universe():\n"
        "  try:\n"
        "    token, resolved = loader.resolve_token(sym, None)\n"
        "    df = loader._load_from_db(token, '5m', from_date.isoformat(), to_date.isoformat())\n"
        "    n=len(df)\n"
        "    if n>=10000: ok+=1\n"
        "    else: sparse+=1; print(f'sparse {resolved} {n}')\n"
        "  except Exception as e:\n"
        "    sparse+=1; print('err', sym, e)\n"
        "print(f'OK_FULL={ok} SPARSE={sparse}')\n"
        "db.close()\n"
        "PY",
    ]
    cid = send(cmds, timeout=180)
    print("CID", cid)
    show(wait(cid, 200))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "start":
        start_host_nohup()
    elif cmd == "kill_old":
        kill_old()
    elif cmd == "status":
        status()
    elif cmd == "diagnose":
        diagnose()
    elif cmd == "pull":
        pull_report()
    else:
        raise SystemExit(f"unknown {cmd}")

