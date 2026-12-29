#!/usr/bin/env python3
"""Ranked re-OFAT for SWING-EMA / SWING-RSI only (live-parity top_n)."""
from __future__ import annotations
import json, os, pickle
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
import pandas as pd

os.environ.setdefault("SWING_USE_RANK", "1")
os.environ.setdefault("BACKTEST_TOP_N", "15")
os.environ.setdefault("MIN_TRADES", "4")
os.environ.setdefault("SWING_REPORT", "/tmp/refine_swing_ema_rsi.json")

# Import after env
import refine_swing_wr_pnl as R

# Focused grids
R.GRIDS = {
    "SWING-EMA": [
        ("baseline", {}),
        ("sep_0.05", {"min_ema_sep_pct": 0.05}),
        ("sep_0.10", {"min_ema_sep_pct": 0.10}),
        ("vol_1.00", {"vol_mult": 1.00}),
        ("vol_0.95", {"vol_mult": 0.95}),
        ("ext_3.5", {"max_extension_atr": 3.5}),
        ("ext_4.0", {"max_extension_atr": 4.0}),
        ("trail_4.0", {"trail_pct": 4.0}),
        ("trail_7.0", {"trail_pct": 7.0}),
        ("atr_1.5", {"atr_stop_mult": 1.5}),
        ("atr_2.5", {"atr_stop_mult": 2.5}),
        ("target_2.0", {"target_r": 2.0}),
        ("target_3.5", {"target_r": 3.5}),
        ("hold_25", {"max_hold_days": 25}),
        ("hold_60", {"max_hold_days": 60}),
        ("combo_freq", {"min_ema_sep_pct": 0.05, "vol_mult": 1.0, "max_extension_atr": 3.5, "trail_pct": 5.5}),
        ("combo_wr", {"min_ema_sep_pct": 0.10, "vol_mult": 1.15, "atr_stop_mult": 1.75, "target_r": 2.0, "trail_pct": 4.0}),
        ("combo_pnl", {"min_ema_sep_pct": 0.05, "vol_mult": 1.0, "max_extension_atr": 4.0, "target_r": 3.0, "atr_stop_mult": 2.25, "max_hold_days": 60}),
    ],
    "SWING-RSI": [
        ("baseline", {}),
        ("entry_28", {"rsi_entry": 28}),
        ("entry_30", {"rsi_entry": 30}),
        ("entry_32", {"rsi_entry": 32}),
        ("entry_33", {"rsi_entry": 33}),
        ("entry_36", {"rsi_entry": 36}),
        ("exit_52", {"rsi_exit": 52}),
        ("exit_55", {"rsi_exit": 55}),
        ("exit_60", {"rsi_exit": 60}),
        ("exit_65", {"rsi_exit": 65}),
        ("vol_0.9", {"vol_mult": 0.9}),
        ("vol_1.05", {"vol_mult": 1.05}),
        ("vol_1.15", {"vol_mult": 1.15}),
        ("atr_1.5", {"atr_stop_mult": 1.5}),
        ("atr_2.5", {"atr_stop_mult": 2.5}),
        ("target_1.8", {"target_r": 1.8}),
        ("target_2.5", {"target_r": 2.5}),
        ("hold_12", {"max_hold_days": 12}),
        ("hold_18", {"max_hold_days": 18}),
        ("combo_wr", {"rsi_entry": 32, "rsi_exit": 55, "vol_mult": 1.05, "atr_stop_mult": 1.75, "target_r": 2.0}),
        ("combo_pnl", {"rsi_entry": 33, "rsi_exit": 62, "vol_mult": 1.0, "target_r": 2.5, "max_hold_days": 18, "atr_stop_mult": 2.25}),
    ],
}

# Stricter promote: require positive PnL improvement and WR not worse
_old = R.refine_code

def refine_code(all_frames, code, end):
    out = _old(all_frames, code, end)
    base = out["baseline"]["metrics"]
    best = out["selected"]
    bm, sm = base, best["metrics"]
    promote = (
        best["label"] != "baseline"
        and sm["total_trades"] >= R.MIN_TRADES
        and sm["total_pnl"] > bm["total_pnl"]
        and sm["win_rate"] >= bm["win_rate"] - 0.5
        and sm["total_pnl"] > 0
    )
    # also allow WR lift with similar PnL
    if not promote and best["label"] != "baseline":
        promote = (
            sm["total_trades"] >= R.MIN_TRADES
            and sm["win_rate"] >= bm["win_rate"] + 3
            and sm["total_pnl"] >= bm["total_pnl"] * 0.95
            and sm["total_pnl"] > 0
        )
    out["promote"] = promote
    # If selected is a loser vs baseline, force selected=baseline for reporting
    if not promote:
        out["selected"] = out["baseline"]
        out["selected"]["label"] = "baseline"
        out["selected"]["overrides"] = {}
    return out

R.refine_code = refine_code

def main():
    print("EMA/RSI ranked refine", datetime.utcnow().isoformat(), flush=True)
    frames, end, source = R.load_frames()
    report = {
        "generated_at": datetime.utcnow().isoformat()+"Z",
        "source": source,
        "eval_days": R.EVAL_DAYS,
        "top_n": R.TOP_N,
        "mode": "ranked",
        "strategies": {},
    }
    for code in ("SWING-EMA", "SWING-RSI"):
        report["strategies"][code] = R.refine_code(frames, code, end)
    Path(os.environ["SWING_REPORT"]).write_text(json.dumps(report, indent=2, default=str))
    print("Wrote", os.environ["SWING_REPORT"], flush=True)
    for code, block in report["strategies"].items():
        sel = block["selected"]
        print(code, "promote", block["promote"], sel.get("label"), sel["metrics"], flush=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
