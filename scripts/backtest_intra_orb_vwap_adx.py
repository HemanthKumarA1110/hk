#!/usr/bin/env python3
"""Quick synthetic + optional cache backtest for INTRA-ORB-VWAP-ADX.

Produces docs/INTRA_ORB_VWAP_ADX_BT_SUMMARY.json for the Phase 7 report.
"""

from __future__ import annotations

import json
import os
import pickle
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "shared"))

from trading_shared.strategies.intraday_desk.backtest import run_intraday_strategy_backtest
from trading_shared.strategies.intraday_desk.variations import variations_for


def _synth_symbol(seed: int, days: int = 40) -> pd.DataFrame:
    rows = []
    price = 100.0 + seed
    for d in range(days):
        day = datetime(2025, 1, 6) + timedelta(days=d)
        if day.weekday() >= 5:
            continue
        t = day.replace(hour=9, minute=15)
        day_base = price
        for i in range(75):  # ~09:15–15:30
            drift = 0.08 * ((seed % 3) - 1) + (0.12 if 3 <= i <= 20 else 0.02)
            if i < 3:
                close = day_base + (0.1 if i == 2 else 0)
                open_ = day_base
                high = max(open_, close) + 0.25
                low = min(open_, close) - 0.25
                vol = 20_000
            else:
                open_ = price
                close = price + drift + ((i + seed) % 7 - 3) * 0.03
                high = max(open_, close) + 0.2
                low = min(open_, close) - 0.15
                vol = 55_000 if i < 25 else 25_000
                price = close
            rows.append(
                {
                    "timestamp": t,
                    "open": open_,
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": vol,
                }
            )
            t += timedelta(minutes=5)
        price = day_base + (0.3 if seed % 2 == 0 else -0.2)
    return pd.DataFrame(rows)


def load_frames():
    for path in (
        os.environ.get("CANDLE_CACHE_ADX", "/tmp/intra_orb_vwap_adx_frames.pkl"),
        os.environ.get("CANDLE_CACHE_VWAP", "/tmp/intra_vwap_orb_frames.pkl"),
        os.environ.get("CANDLE_CACHE_ORB", "/tmp/intra_orb_frames.pkl"),
        str(ROOT / "scripts" / "intra_vwap_orb_frames.pkl"),
    ):
        if path and os.path.isfile(path):
            with open(path, "rb") as f:
                payload = pickle.load(f)
            if payload and payload.get("frames"):
                return payload, path
    frames = [(f"SYN{i}", _synth_symbol(i, days=45)) for i in range(6)]
    return {
        "frames": frames,
        "from_date": "2025-01-06",
        "to_date": "2025-02-20",
        "source": "synthetic",
    }, "synthetic"


def split(frames, a, b):
    out = []
    for sym, df in frames:
        n = len(df)
        part = df.iloc[int(n * a) : int(n * b)].reset_index(drop=True)
        if len(part) >= 40:
            out.append((sym, part))
    return out


def summarize(res: dict) -> dict:
    return {
        "trades": int(res.get("total_trades") or 0),
        "win_rate": float(res.get("win_rate") or 0),
        "profit_factor": float(res.get("profit_factor") or 0),
        "expectancy": float(res.get("expectancy") or 0),
        "net_pnl": float(res.get("total_pnl") or 0),
        "max_dd": float(res.get("max_drawdown") or 0),
        "avg_r": float(res.get("avg_r") or 0),
        "costs": float(res.get("total_costs") or 0),
        "long": int(res.get("long_trades") or 0),
        "short": int(res.get("short_trades") or 0),
        "max_cl": int(res.get("max_consec_losses") or 0),
    }


def run_pack(frames, params):
    capital = 100_000.0
    risk = float(params.get("risk_pct") or 0.6)
    # Equal-weight per symbol
    per = capital / max(len(frames), 1)
    agg = {
        "total_trades": 0,
        "winning_trades": 0,
        "losing_trades": 0,
        "total_pnl": 0.0,
        "total_costs": 0.0,
        "gross_pnl": 0.0,
        "long_trades": 0,
        "short_trades": 0,
        "max_drawdown": 0.0,
        "avg_r": 0.0,
        "r_sum": 0.0,
        "r_n": 0,
    }
    wins_pnl = 0.0
    loss_pnl = 0.0
    for sym, df in frames:
        res = run_intraday_strategy_backtest(
            df, "INTRA-ORB-VWAP-ADX", sym, initial_capital=per, risk_pct=risk, params=params
        )
        agg["total_trades"] += int(res.get("total_trades") or 0)
        agg["winning_trades"] += int(res.get("winning_trades") or 0)
        agg["losing_trades"] += int(res.get("losing_trades") or 0)
        agg["total_pnl"] += float(res.get("total_pnl") or 0)
        agg["total_costs"] += float(res.get("total_costs") or 0)
        agg["gross_pnl"] += float(res.get("gross_pnl") or 0)
        agg["long_trades"] += int(res.get("long_trades") or 0)
        agg["short_trades"] += int(res.get("short_trades") or 0)
        agg["max_drawdown"] = max(agg["max_drawdown"], float(res.get("max_drawdown") or 0))
        avg_r = res.get("avg_r")
        n = int(res.get("total_trades") or 0)
        if avg_r is not None and n:
            agg["r_sum"] += float(avg_r) * n
            agg["r_n"] += n
        wins_pnl += float(res.get("avg_winner") or 0) * int(res.get("winning_trades") or 0)
        loss_pnl += abs(float(res.get("avg_loser") or 0)) * int(res.get("losing_trades") or 0)
    trades = agg["total_trades"]
    wr = round(agg["winning_trades"] / trades * 100, 2) if trades else 0.0
    pf = round(wins_pnl / loss_pnl, 2) if loss_pnl > 0 else (0.0 if wins_pnl <= 0 else 99.0)
    exp = round(agg["total_pnl"] / trades, 2) if trades else 0.0
    return {
        "total_trades": trades,
        "winning_trades": agg["winning_trades"],
        "losing_trades": agg["losing_trades"],
        "win_rate": wr,
        "profit_factor": pf,
        "expectancy": exp,
        "total_pnl": round(agg["total_pnl"], 2),
        "total_costs": round(agg["total_costs"], 2),
        "max_drawdown": round(agg["max_drawdown"], 2),
        "avg_r": round(agg["r_sum"] / agg["r_n"], 4) if agg["r_n"] else 0.0,
        "long_trades": agg["long_trades"],
        "short_trades": agg["short_trades"],
        "max_consec_losses": 0,
    }


def main():
    payload, src = load_frames()
    frames = payload["frames"]
    if os.environ.get("QUICK") == "1":
        frames = frames[:4]
    packs = variations_for("INTRA-ORB-VWAP-ADX")
    if os.environ.get("QUICK") == "1":
        packs = {k: packs[k] for k in ("A_baseline", "B_confirmed_breakout", "E_vol_filter", "H_full_optimized")}

    train = split(frames, 0.0, 0.6)
    oos = split(frames, 0.6, 1.0)
    rows = []
    print(f"Source={src} symbols={len(frames)} {payload.get('from_date')}->{payload.get('to_date')}")
    for key, params in packs.items():
        print(f"  {key}...", flush=True)
        full = summarize(run_pack(frames, params))
        is_m = summarize(run_pack(train, params)) if train else full
        oos_m = summarize(run_pack(oos, params)) if oos else full
        rows.append({"variation": key, "full": full, "in_sample": is_m, "oos": oos_m})
        print(
            f"    n={full['trades']} WR={full['win_rate']} PF={full['profit_factor']} "
            f"EXP={full['expectancy']} PnL={full['net_pnl']} DD={full['max_dd']} "
            f"| OOS EXP={oos_m['expectancy']} PnL={oos_m['net_pnl']}"
        )

    base = next(r for r in rows if r["variation"] == "A_baseline")
    # Edge verdict: positive OOS expectancy AND PF>=1 AND enough trades
    edge = (
        base["oos"]["expectancy"] > 0
        and base["oos"]["profit_factor"] >= 1.0
        and base["full"]["trades"] >= 20
    )
    out = {
        "strategy_code": "INTRA-ORB-VWAP-ADX",
        "source": src,
        "meta": {
            "from_date": payload.get("from_date"),
            "to_date": payload.get("to_date"),
            "symbols": len(frames),
            "data_kind": payload.get("source", src),
        },
        "rows": rows,
        "meaningful_edge": edge,
        "live_default_enabled": False,
        "recommendation": (
            "KEEP DISABLED FOR LIVE — synthetic/insufficient Angel confirmation"
            if src == "synthetic" or not edge
            else "Candidate for limited live enable after more Angel OOS confirmation"
        ),
    }
    path = ROOT / "docs" / "INTRA_ORB_VWAP_ADX_BT_SUMMARY.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"Wrote {path}")
    print(f"meaningful_edge={edge} recommendation={out['recommendation']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
