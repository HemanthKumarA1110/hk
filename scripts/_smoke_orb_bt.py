#!/usr/bin/env python3
import base64
import json
import os
import subprocess
import time

REGION = "eu-north-1"
INSTANCE = "i-0f00fae4968e466e1"
TEMP = os.environ["TEMP"]

py = r'''
import traceback
import pickle
from trading_shared.strategies.intraday_desk.intra_orb_tuning import INTRA_ORB_DEFAULTS
from trading_shared.strategies.intraday_desk.backtest import run_intraday_universe_backtest

payload = pickle.load(open("/tmp/intra_orb_frames_1y.pkl", "rb"))
frames = payload["frames"][:8]
print("frames", len(frames), payload.get("from_date"), payload.get("to_date"), flush=True)
params = dict(INTRA_ORB_DEFAULTS)
picks = [{"symbol": s, "score": 1.0} for s, _ in frames]
try:
    res = run_intraday_universe_backtest(
        loader=None, user_id=1, strategy_code="INTRA-ORB", exchange="NSE", interval="5m",
        from_date="", to_date="", use_demo_data=False, initial_capital=100000, risk_pct=1.0,
        top_n=len(picks), params=params, symbol_frames=frames, picks=picks,
    )
    print("OK trades", res.get("total_trades"), "pnl", res.get("total_pnl"), "wr", res.get("win_rate"), flush=True)
except Exception:
    traceback.print_exc()
'''

b64 = base64.b64encode(py.encode()).decode()
cmds = [
    f"printf '%s' '{b64}' | base64 -d > /tmp/smoke_orb.py",
    "docker cp /tmp/smoke_orb.py trading-strategy-engine:/tmp/smoke_orb.py",
    "docker exec trading-strategy-engine ls -lh /tmp/intra_orb_frames_1y.pkl || true",
    # pickle may only be on host from docker exec filesystem - check both
    "ls -lh /var/lib/docker/volumes 2>/dev/null | head -3 || true",
    "docker exec trading-strategy-engine python /tmp/smoke_orb.py",
]
path = os.path.join(TEMP, "ssm-smoke.json")
json.dump({"commands": cmds}, open(path, "w"))
r = subprocess.run(
    [
        "aws", "ssm", "send-command", "--region", REGION,
        "--instance-ids", INSTANCE, "--document-name", "AWS-RunShellScript",
        "--parameters", f"file://{path}", "--timeout-seconds", "300",
        "--query", "Command.CommandId", "--output", "text",
    ],
    capture_output=True,
    text=True,
)
cid = r.stdout.strip()
print("CID", cid, r.stderr)
deadline = time.time() + 240
while time.time() < deadline:
    time.sleep(8)
    r = subprocess.run(
        [
            "aws", "ssm", "get-command-invocation", "--region", REGION,
            "--command-id", cid, "--instance-id", INSTANCE, "--output", "json",
        ],
        capture_output=True,
    )
    d = json.loads(r.stdout.decode("utf-8", "replace"))
    if d.get("Status") in ("Success", "Failed", "Cancelled", "TimedOut"):
        print("Status", d.get("Status"), d.get("ResponseCode"))
        print((d.get("StandardOutputContent") or "").encode("ascii", "replace").decode())
        print("ERR", (d.get("StandardErrorContent") or "").encode("ascii", "replace").decode()[:4000])
        break
