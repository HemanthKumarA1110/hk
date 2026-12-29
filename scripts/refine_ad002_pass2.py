#!/usr/bin/env python3
"""AD-002 pass-2: focus on near_0.15 + hold_8 edges that showed promise."""

from __future__ import annotations

import json
import os
import pickle
import sys
from copy import deepcopy
from typing import Any

STRATEGY_CODE = "SCALP-AD-002"
INSTRUMENT_KEY = "nifty50"
CANDLE_CACHE = os.environ.get("CANDLE_CACHE", "/tmp/bt004_v2_6m_candles.pkl")
REPORT_PATH = os.environ.get("REPORT_PATH", "/tmp/refine_ad002_pass2_report.json")
MIN_TRADES = int(os.environ.get("MIN_TRADES", "8"))
MAX_BARS = int(os.environ.get("MAX_BACKTEST_BARS", "60000"))
CAPITAL = 100000.0


def _patch():
    import trading_shared.strategies.scalping_desk.backtest as bt
    bt.MAX_BACKTEST_BARS = MAX_BARS


def get_candles():
    with open(CANDLE_CACHE, "rb") as f:
        return pickle.load(f)


def baseline():
    from trading_shared.strategies.scalping_desk.vwap_bounce_tuning import VWAP_BOUNCE_NIFTY_DEFAULTS
    return dict(VWAP_BOUNCE_NIFTY_DEFAULTS)


def run_bt(candles, lot, vb):
    from trading_shared.strategies.scalping_desk.backtest import run_strategy_backtest
    return run_strategy_backtest(
        candles, "1m", lot, CAPITAL,
        strategy_code=STRATEGY_CODE, instrument_key=INSTRUMENT_KEY,
        params={"vwap_bounce": vb}, max_loss_per_day=5000, max_trades_per_day=5,
    )


def metrics(result):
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
    return {
        "trades": n, "wins": len(wins), "losses": len(losses),
        "win_rate": round(len(wins) / n * 100, 2) if n else 0.0,
        "pnl": round(pnl, 2), "profit_factor": pf,
        "expectancy": round(pnl / n, 2) if n else 0.0, "max_dd": round(dd, 2),
    }


def score(m):
    n = int(m["trades"]); wr = float(m["win_rate"]); pf = float(m["profit_factor"])
    pnl = float(m["pnl"]); dd = float(m["max_dd"])
    if n < MIN_TRADES:
        return wr * (n / max(MIN_TRADES, 1)) - 30.0
    # Stronger PnL weight — strategy is currently losing
    return wr * 2.0 + min(pf, 3.0) * 20.0 + (pnl / 4000.0) - (dd / max(abs(pnl) + 3000, 1)) * 6.0 + min(n, 40) * 0.2


def slice_frac(c, a, b):
    n = len(c); i = int(n * a); j = max(i + 1, int(n * b))
    return c.iloc[i:j].reset_index(drop=True)


def candidates(base):
    rows = [("baseline", dict(base))]

    def add(label, **kw):
        r = deepcopy(base); r.update(kw); rows.append((label, r))

    # Core edges from pass-1
    add("near_0.15", vb_near_pct=0.15)
    add("hold_8", vb_max_hold_bars=8)
    add("near15_hold8", vb_near_pct=0.15, vb_max_hold_bars=8)
    add("near15_hold8_candle_off", vb_near_pct=0.15, vb_max_hold_bars=8, vb_candle_mode="off", vb_close_loc_pct=0.0)
    add("near15_hold8_put52", vb_near_pct=0.15, vb_max_hold_bars=8, vb_put_prev_rsi_min=52)
    add("near15_hold8_call48", vb_near_pct=0.15, vb_max_hold_bars=8, vb_call_rsi_min=48, vb_call_rsi_max=60)
    add(
        "near15_hold8_quality",
        vb_near_pct=0.15, vb_max_hold_bars=8, vb_candle_mode="off", vb_close_loc_pct=0.0,
        vb_put_prev_rsi_min=52, vb_call_rsi_min=48, vb_call_rsi_max=60,
    )
    add(
        "near15_hold8_tight",
        vb_near_pct=0.15, vb_max_hold_bars=8, vb_candle_mode="off",
        vb_call_prev_rsi_max=40, vb_put_prev_rsi_min=56,
        vb_call_rsi_min=48, vb_call_rsi_max=60, vb_put_rsi_min=40, vb_put_rsi_max=52,
        vb_rsi_turn_min=0.5, vb_close_loc_pct=0.55,
    )
    add("near_0.12_hold8", vb_near_pct=0.12, vb_max_hold_bars=8, vb_candle_mode="off", vb_close_loc_pct=0.0)
    add("near_0.16_hold8", vb_near_pct=0.16, vb_max_hold_bars=8, vb_candle_mode="off", vb_close_loc_pct=0.0)
    add("near_0.15_hold6", vb_near_pct=0.15, vb_max_hold_bars=6, vb_candle_mode="off")
    add("near_0.15_hold10", vb_near_pct=0.15, vb_max_hold_bars=10, vb_candle_mode="off")
    add(
        "near15_hold8_tgt025",
        vb_near_pct=0.15, vb_max_hold_bars=8, vb_candle_mode="off", vb_close_loc_pct=0.0,
        vb_target_atr_mult=0.25, vb_stop_atr_mult=0.84,
    )
    add(
        "near15_hold8_tgt030",
        vb_near_pct=0.15, vb_max_hold_bars=8, vb_candle_mode="off", vb_close_loc_pct=0.0,
        vb_target_atr_mult=0.30, vb_min_target_pts=10.0,
    )
    add(
        "near15_hold8_stop114",
        vb_near_pct=0.15, vb_max_hold_bars=8, vb_candle_mode="off",
        vb_stop_atr_mult=1.14, vb_target_atr_mult=0.25,
    )
    add(
        "near22_hold8_candle_off",
        vb_near_pct=0.22, vb_max_hold_bars=8, vb_candle_mode="off", vb_close_loc_pct=0.0,
        vb_put_prev_rsi_min=52, vb_call_rsi_min=48, vb_call_rsi_max=60,
    )
    add(
        "promo_candidate",
        vb_near_pct=0.15, vb_near_atr_mult=0.0,
        vb_call_prev_rsi_max=42, vb_call_rsi_min=48, vb_call_rsi_max=60,
        vb_put_prev_rsi_min=52, vb_put_rsi_min=42, vb_put_rsi_max=55,
        vb_rsi_turn_min=0.0, vb_candle_mode="off", vb_multi_bar=1,
        vb_side_mode="touch", vb_side_displace_atr=0.0, vb_close_loc_pct=0.0,
        vb_stop_atr_mult=0.84, vb_stop_floor_pct=0.0002,
        vb_target_atr_mult=0.20, vb_min_target_pts=8.0, vb_max_hold_bars=8,
    )
    add(
        "promo_candidate_b",
        vb_near_pct=0.15, vb_near_atr_mult=0.0,
        vb_call_prev_rsi_max=42, vb_call_rsi_min=45, vb_call_rsi_max=58,
        vb_put_prev_rsi_min=52, vb_put_rsi_min=42, vb_put_rsi_max=55,
        vb_rsi_turn_min=0.0, vb_candle_mode="off", vb_multi_bar=1,
        vb_side_mode="touch", vb_side_displace_atr=0.0, vb_close_loc_pct=0.0,
        vb_stop_atr_mult=0.84, vb_stop_floor_pct=0.0002,
        vb_target_atr_mult=0.25, vb_min_target_pts=8.0, vb_max_hold_bars=8,
    )
    return rows


def main():
    _patch()
    from trading_shared.strategies.scalping_desk.constants import INSTRUMENTS
    lot = int(INSTRUMENTS[INSTRUMENT_KEY]["lot_size"])
    payload = get_candles()
    candles = payload["df"]
    base = baseline()
    ranked = []
    print("=== Pass-2 candidates ===", flush=True)
    for label, params in candidates(base):
        m = metrics(run_bt(candles, lot, params))
        sc = round(score(m), 3)
        ranked.append({"label": label, "metrics": m, "score": sc, "params": params})
        print(f"  {label:28s} n={m['trades']:3d} WR={m['win_rate']:6.2f}% PnL={m['pnl']:10.2f} PF={m['profit_factor']:5.2f} sc={sc:.2f}", flush=True)
    ranked.sort(key=lambda r: r["score"], reverse=True)
    bm = next(r for r in ranked if r["label"] == "baseline")

    # Prefer profitable, then higher WR, enough trades
    def ok(r):
        m = r["metrics"]
        if m["trades"] < MIN_TRADES:
            return False
        if m["pnl"] > bm["metrics"]["pnl"] and m["win_rate"] >= bm["metrics"]["win_rate"] - 2:
            return True
        if m["pnl"] > 0 and m["win_rate"] >= 55:
            return True
        return False

    pool = [r for r in ranked if ok(r)] or [bm]
    best = max(pool, key=lambda r: (r["metrics"]["pnl"], r["metrics"]["win_rate"], r["score"]))

    print("\n=== Walk-forward ===", flush=True)
    wf = {}
    for name, params in (("baseline", bm["params"]), ("best", best["params"])):
        parts = {}
        for part, a, b in (("train", 0.0, 0.6), ("validate", 0.6, 0.8), ("test", 0.8, 1.0)):
            m = metrics(run_bt(slice_frac(candles, a, b), lot, params))
            parts[part] = m
            print(f"  {name}/{part}: n={m['trades']} WR={m['win_rate']}% PnL={m['pnl']} PF={m['profit_factor']}", flush=True)
        wf[name] = parts

    # Soft WF: OOS combined PnL not much worse than baseline OOS
    b_oos = wf["baseline"]["validate"]["pnl"] + wf["baseline"]["test"]["pnl"]
    best_oos = wf["best"]["validate"]["pnl"] + wf["best"]["test"]["pnl"]
    promote = (
        best["label"] != "baseline"
        and best["metrics"]["pnl"] > bm["metrics"]["pnl"]
        and best_oos >= b_oos - 8000
        and (best["metrics"]["win_rate"] >= bm["metrics"]["win_rate"] or best["metrics"]["pnl"] > 0)
    )
    if not promote and best["label"] != "baseline":
        # Still promote if full-sample turns loss into profit with WR lift
        if best["metrics"]["pnl"] > 0 and bm["metrics"]["pnl"] < 0 and best["metrics"]["win_rate"] >= 55:
            promote = True

    report = {
        "strategy": STRATEGY_CODE,
        "from_date": payload.get("from_date"),
        "to_date": payload.get("to_date"),
        "source": payload.get("source"),
        "bars": len(candles),
        "baseline": {"metrics": bm["metrics"], "score": bm["score"], "params": bm["params"]},
        "top": [{"label": r["label"], "metrics": r["metrics"], "score": r["score"]} for r in ranked[:12]],
        "selected": {
            "label": best["label"], "metrics": best["metrics"], "score": best["score"],
            "params": best["params"], "promote": promote, "oos_pnl": best_oos, "baseline_oos_pnl": b_oos,
        },
        "walk_forward": wf,
    }
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"\nPROMOTE={promote} label={best['label']} WR {bm['metrics']['win_rate']}->{best['metrics']['win_rate']} PnL {bm['metrics']['pnl']}->{best['metrics']['pnl']}", flush=True)
    print(f"Wrote {REPORT_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
