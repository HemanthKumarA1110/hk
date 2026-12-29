#!/usr/bin/env python3
"""SCALP-BT-004 V2 optimize + 6-month Angel One backtest (Nifty 50 ORB).

Compares live V1 defaults vs ATR-normalized V2 starting point, runs a light
OFAT around V2 knobs, then walk-forward (60/20/20) on the best candidate.

Usage (on app host with Angel session):
  BACKTEST_DAYS=180 FORCE_RELOAD=1 python scripts/optimize_scalp_bt004_v2_6m.py
"""

from __future__ import annotations

import asyncio
import json
import os
import pickle
import sys
from copy import deepcopy
from datetime import date, timedelta
from typing import Any

STRATEGY_CODE = "SCALP-BT-004"
INSTRUMENT_KEY = "nifty50"
BACKTEST_DAYS = int(os.environ.get("BACKTEST_DAYS", "180"))
CANDLE_CACHE = os.environ.get("CANDLE_CACHE", "/tmp/bt004_v2_6m_candles.pkl")
REPORT_PATH = os.environ.get("REPORT_PATH", "/tmp/optimize_scalp_bt004_v2_6m_report.json")
QUICK = os.environ.get("QUICK", "0") == "1"
MIN_TRADES = int(os.environ.get("MIN_TRADES", "8"))
MAX_BARS = int(os.environ.get("MAX_BACKTEST_BARS", "60000"))
USER_ID = int(os.environ.get("BACKTEST_USER_ID", "1"))
CAPITAL = float(os.environ.get("BACKTEST_CAPITAL", "100000"))
MAX_LOSS = float(os.environ.get("MAX_LOSS_PER_DAY", "5000"))
MAX_TRADES = int(os.environ.get("MAX_TRADES_PER_DAY", "5"))


def _patch_backtest_limits() -> None:
    import trading_shared.strategies.scalping_desk.backtest as bt

    bt.MAX_BACKTEST_BARS = MAX_BARS


async def load_candles(user_id: int):
    import trading_shared.strategies.scalping_desk.service as svc_mod
    from trading_shared.db.session import SessionLocal
    from trading_shared.strategies.scalping_desk.service import ScalpingDeskService

    svc_mod.BACKTEST_CHUNK_DELAY_SEC = float(os.environ.get("BACKTEST_CHUNK_DELAY_SEC", "1.5"))
    # Allow full 6-month window through the desk loader (UI still caps at 60d).
    svc_mod.BACKTEST_MAX_DAYS = max(BACKTEST_DAYS, getattr(svc_mod, "BACKTEST_MAX_DAYS", 60))
    to_date = date.today()
    from_date = (to_date - timedelta(days=BACKTEST_DAYS)).isoformat()
    db = SessionLocal()
    try:
        svc = ScalpingDeskService(db, user_id, INSTRUMENT_KEY)
        df, source, notes = await svc._load_desk_backtest_candles(from_date, to_date.isoformat(), "1m")
        if notes:
            print("notes:", "; ".join(notes), flush=True)
        return df, source, from_date, to_date.isoformat()
    finally:
        db.close()


def get_candles(user_id: int):
    if os.path.isfile(CANDLE_CACHE) and os.environ.get("FORCE_RELOAD") != "1":
        with open(CANDLE_CACHE, "rb") as f:
            payload = pickle.load(f)
        print(
            f"Loaded cache {CANDLE_CACHE}: bars={len(payload['df']):,} "
            f"source={payload['source']} {payload['from_date']}→{payload['to_date']}",
            flush=True,
        )
        return payload["df"], payload["source"], payload["from_date"], payload["to_date"]

    print(f"Fetching Angel One / DB candles for last {BACKTEST_DAYS} days…", flush=True)
    df, source, from_date, to_date = asyncio.run(load_candles(user_id))
    with open(CANDLE_CACHE, "wb") as f:
        pickle.dump({"df": df, "source": source, "from_date": from_date, "to_date": to_date}, f)
    print(f"Cached candles → {CANDLE_CACHE} bars={len(df):,} source={source}", flush=True)
    return df, source, from_date, to_date


def v1_params() -> dict[str, Any]:
    from trading_shared.strategies.scalping_desk.orb_breakout_tuning import ORB_BREAKOUT_NIFTY_DEFAULTS

    return dict(ORB_BREAKOUT_NIFTY_DEFAULTS)


def v2_params() -> dict[str, Any]:
    from trading_shared.strategies.scalping_desk.orb_breakout_tuning import ORB_BREAKOUT_NIFTY_V2

    return dict(ORB_BREAKOUT_NIFTY_V2)


def run_bt(candles, lot: int, capital: float, orb: dict[str, Any]) -> dict[str, Any]:
    from trading_shared.strategies.scalping_desk.backtest import run_strategy_backtest

    return run_strategy_backtest(
        candles,
        "1m",
        lot,
        capital,
        strategy_code=STRATEGY_CODE,
        instrument_key=INSTRUMENT_KEY,
        params={"orb_breakout": orb},
        max_loss_per_day=MAX_LOSS,
        max_trades_per_day=MAX_TRADES,
    )


def consecutive_streaks(trades: list[dict[str, Any]]) -> tuple[int, int]:
    max_w = max_l = cur_w = cur_l = 0
    for t in trades:
        if float(t.get("pnl") or 0) > 0:
            cur_w += 1
            cur_l = 0
            max_w = max(max_w, cur_w)
        else:
            cur_l += 1
            cur_w = 0
            max_l = max(max_l, cur_l)
    return max_w, max_l


def metrics(result: dict[str, Any]) -> dict[str, Any]:
    trades = result.get("trades") or []
    n = int(result.get("total_trades") or 0)
    pnl = float(result.get("total_pnl") or 0)
    wins = [t for t in trades if float(t.get("pnl") or 0) > 0]
    losses = [t for t in trades if float(t.get("pnl") or 0) <= 0]
    gp = sum(float(t.get("pnl") or 0) for t in wins)
    gl = abs(sum(float(t.get("pnl") or 0) for t in losses))
    pf = round(gp / gl, 2) if gl else (round(gp, 2) if gp else 0.0)
    eq = peak = dd = 0.0
    for t in trades:
        eq += float(t.get("pnl") or 0)
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    mw, ml = consecutive_streaks(trades)
    calls = sum(1 for t in trades if str(t.get("signal_type") or "").upper() == "CALL")
    puts = n - calls
    return {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / n * 100, 2) if n else 0.0,
        "pnl": round(pnl, 2),
        "profit_factor": pf,
        "expectancy": round(pnl / n, 2) if n else 0.0,
        "max_dd": round(dd, 2),
        "max_win_streak": mw,
        "max_loss_streak": ml,
        "calls": calls,
        "puts": puts,
        "avg_win": round(gp / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gl / len(losses), 2) if losses else 0.0,
    }


def score(m: dict[str, Any]) -> float:
    n = int(m.get("trades") or 0)
    wr = float(m.get("win_rate") or 0)
    pf = float(m.get("profit_factor") or 0)
    pnl = float(m.get("pnl") or 0)
    dd = float(m.get("max_dd") or 0)
    if n < MIN_TRADES:
        return wr * (n / max(MIN_TRADES, 1)) - 25.0
    return wr * 1.5 + min(pf, 3.0) * 18.0 + (pnl / 8000.0) - (dd / 10000.0) + min(n, 40) * 0.2


def slice_by_frac(candles, start_f: float, end_f: float):
    n = len(candles)
    a = int(n * start_f)
    b = max(a + 1, int(n * end_f))
    return candles.iloc[a:b].reset_index(drop=True)


def ofat_candidates(base: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    rows: list[tuple[str, dict[str, Any]]] = [("v2_start", dict(base))]
    grids: dict[str, list[Any]] = {
        "orb_or_range_atr_min": [2.0, 2.5, 3.0, 3.5, 4.0],
        "orb_or_range_atr_max": [5.0, 5.5, 6.0, 6.5, 7.5, 8.5],
        "orb_buffer_atr_mult": [0.05, 0.08, 0.10, 0.12, 0.15, 0.20],
        "orb_stop_atr_mult": [0.6, 0.7, 0.8, 0.9, 1.0, 1.2],
        "orb_target_sl_mult": [1.5, 1.8, 2.0, 2.2],
        "orb_momentum_atr_mult": [0.20, 0.25, 0.30, 0.35, 0.40, 0.50],
        "orb_vol_min": [1.05, 1.10, 1.15, 1.20, 1.25, 1.35],
        "orb_max_vwap_dist_atr": [1.0, 1.5, 2.0, 2.5, 3.0, 0.0],
        "orb_max_hold_bars": [8, 10, 12, 15],
        "orb_ema_slope_bars": [2, 3, 5],
    }
    if QUICK:
        grids = {
            "orb_or_range_atr_min": [2.5, 3.0, 3.5],
            "orb_or_range_atr_max": [5.5, 6.5, 7.5],
            "orb_stop_atr_mult": [0.7, 0.8, 1.0],
            "orb_target_sl_mult": [1.5, 1.8, 2.0],
            "orb_vol_min": [1.15, 1.20, 1.25],
            "orb_max_vwap_dist_atr": [1.5, 2.0, 2.5],
        }
    for key, values in grids.items():
        for val in values:
            if base.get(key) == val:
                continue
            row = deepcopy(base)
            row[key] = val
            rows.append((f"{key}={val}", row))

    # Filter ablations
    for label, tweak in (
        ("no_vwap", {"orb_require_vwap": False}),
        ("no_ema_slope", {"orb_require_ema_slope": False}),
        ("no_close_outside", {"orb_require_close_outside": False}),
        ("no_vwap_ext", {"orb_max_vwap_dist_atr": 0.0}),
        ("filters_off", {
            "orb_require_vwap": False,
            "orb_require_ema_slope": False,
            "orb_require_close_outside": False,
            "orb_max_vwap_dist_atr": 0.0,
        }),
    ):
        row = deepcopy(base)
        row.update(tweak)
        rows.append((label, row))
    return rows


def combine_winners(base: dict[str, Any], ofat: list[dict[str, Any]]) -> dict[str, Any]:
    """Stack non-conflicting single-factor winners that beat v2_start."""
    by_factor: dict[str, dict[str, Any]] = {}
    v2_score = next((r["score"] for r in ofat if r["label"] == "v2_start"), -1e9)
    for row in ofat:
        label = row["label"]
        if "=" not in label or row["score"] <= v2_score:
            continue
        key, _ = label.split("=", 1)
        prev = by_factor.get(key)
        if prev is None or row["score"] > prev["score"]:
            by_factor[key] = row
    combined = deepcopy(base)
    applied = {}
    for key, row in by_factor.items():
        val = row["params"][key]
        combined[key] = val
        applied[key] = val
    return combined, applied


def main() -> int:
    _patch_backtest_limits()
    from trading_shared.strategies.scalping_desk.constants import INSTRUMENTS

    lot = int(INSTRUMENTS[INSTRUMENT_KEY]["lot_size"])
    candles, source, from_date, to_date = get_candles(USER_ID)
    if candles is None or len(candles) < 500:
        print("ERROR: insufficient candles", flush=True)
        return 1

    print(
        f"Dataset: {len(candles):,} bars · {from_date}→{to_date} · source={source} · lot={lot}",
        flush=True,
    )

    report: dict[str, Any] = {
        "strategy": STRATEGY_CODE,
        "instrument": INSTRUMENT_KEY,
        "from_date": from_date,
        "to_date": to_date,
        "source": source,
        "bars": len(candles),
        "capital": CAPITAL,
        "lot_size": lot,
        "quick": QUICK,
    }

    print("\n=== V1 (live defaults) vs V2 start ===", flush=True)
    comparisons = {}
    for name, params in (("v1", v1_params()), ("v2_start", v2_params())):
        res = run_bt(candles, lot, CAPITAL, params)
        m = metrics(res)
        comparisons[name] = {"metrics": m, "score": round(score(m), 3), "params": params}
        print(
            f"  {name}: trades={m['trades']} WR={m['win_rate']}% PnL={m['pnl']} "
            f"PF={m['profit_factor']} DD={m['max_dd']} score={comparisons[name]['score']}",
            flush=True,
        )
    report["comparison"] = {
        k: {"metrics": v["metrics"], "score": v["score"]} for k, v in comparisons.items()
    }

    print("\n=== OFAT around V2 ===", flush=True)
    base = v2_params()
    ofat_rows = []
    for label, params in ofat_candidates(base):
        res = run_bt(candles, lot, CAPITAL, params)
        m = metrics(res)
        sc = score(m)
        ofat_rows.append({"label": label, "metrics": m, "score": round(sc, 3), "params": params})
        print(
            f"  {label}: n={m['trades']} WR={m['win_rate']}% PnL={m['pnl']} "
            f"PF={m['profit_factor']} score={sc:.2f}",
            flush=True,
        )
    ofat_rows.sort(key=lambda r: r["score"], reverse=True)
    report["ofat_top"] = [
        {"label": r["label"], "metrics": r["metrics"], "score": r["score"]} for r in ofat_rows[:15]
    ]

    combined, applied = combine_winners(base, ofat_rows)
    print(f"\n=== Combined winners applied: {applied or '(none)'} ===", flush=True)
    res_c = run_bt(candles, lot, CAPITAL, combined)
    m_c = metrics(res_c)
    print(
        f"  combined: trades={m_c['trades']} WR={m_c['win_rate']}% PnL={m_c['pnl']} "
        f"PF={m_c['profit_factor']} DD={m_c['max_dd']}",
        flush=True,
    )

    # Best of v2_start / top OFAT / combined
    candidates = [
        ("v2_start", comparisons["v2_start"]["params"], comparisons["v2_start"]["metrics"], comparisons["v2_start"]["score"]),
        ("combined", combined, m_c, round(score(m_c), 3)),
    ]
    best_ofat = ofat_rows[0]
    candidates.append((f"ofat:{best_ofat['label']}", best_ofat["params"], best_ofat["metrics"], best_ofat["score"]))
    best_name, best_params, best_metrics, best_score = max(candidates, key=lambda x: x[3])
    print(f"\nSelected candidate: {best_name} score={best_score}", flush=True)

    # Walk-forward 60/20/20
    print("\n=== Walk-forward (60/20/20) ===", flush=True)
    wf = {}
    for label, params in (("v1", v1_params()), ("v2_start", v2_params()), ("best", best_params)):
        parts = {}
        for name, a, b in (("train", 0.0, 0.6), ("validate", 0.6, 0.8), ("test", 0.8, 1.0)):
            chunk = slice_by_frac(candles, a, b)
            m = metrics(run_bt(chunk, lot, CAPITAL, params))
            parts[name] = m
            print(
                f"  {label}/{name}: n={m['trades']} WR={m['win_rate']}% PnL={m['pnl']} PF={m['profit_factor']}",
                flush=True,
            )
        wf[label] = parts
    report["walk_forward"] = wf
    report["best"] = {
        "name": best_name,
        "score": best_score,
        "metrics": best_metrics,
        "params": best_params,
        "combined_applied": applied,
    }
    report["v1_params"] = v1_params()
    report["v2_start_params"] = v2_params()

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"\nWrote report → {REPORT_PATH}", flush=True)

    # Concise summary block for logs
    print("\n======== SUMMARY ========", flush=True)
    for name in ("v1", "v2_start"):
        m = comparisons[name]["metrics"]
        print(
            f"{name:10s}  trades={m['trades']:4d}  WR={m['win_rate']:6.2f}%  "
            f"PnL={m['pnl']:10.2f}  PF={m['profit_factor']:5.2f}  DD={m['max_dd']:10.2f}",
            flush=True,
        )
    print(
        f"{'best':10s}  trades={best_metrics['trades']:4d}  WR={best_metrics['win_rate']:6.2f}%  "
        f"PnL={best_metrics['pnl']:10.2f}  PF={best_metrics['profit_factor']:5.2f}  "
        f"DD={best_metrics['max_dd']:10.2f}  ({best_name})",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
