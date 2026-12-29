#!/usr/bin/env python3
"""SMC-003 lean verify: only the best edges from partial OFAT, scan_every=1."""

from __future__ import annotations

import json
import os
import pickle
import sys
from copy import deepcopy
from typing import Any

STRATEGY_CODE = "SCALP-SMC-003"
CANDLE_CACHE = os.environ.get("CANDLE_CACHE", "/tmp/bt004_v2_6m_candles.pkl")
REPORT_PATH = os.environ.get("REPORT_PATH", "/tmp/refine_smc003_lean_report.json")
CAPITAL = 100000.0
SMC_MAX_BARS = 60000


def get_candles():
    with open(CANDLE_CACHE, "rb") as f:
        return pickle.load(f)


def baseline():
    from trading_shared.strategies.scalping_desk.smc_orb_fvg_tuning import SMC_ORB_FVG_NIFTY_DEFAULTS
    p = dict(SMC_ORB_FVG_NIFTY_DEFAULTS)
    p["smc_max_bars"] = SMC_MAX_BARS
    p["smc_entry_scan_every"] = 1
    return p


def run_bt(candles, lot, params):
    from trading_shared.strategies.scalping_desk.smc_backtest import run_single_smc_backtest
    p = dict(params)
    p["smc_max_bars"] = SMC_MAX_BARS
    p["smc_entry_scan_every"] = 1
    return run_single_smc_backtest(
        candles, "smc_orb_fvg", lot, CAPITAL,
        instrument_key="nifty50", params=p,
        max_loss_per_day=5000, max_trades_per_day=5,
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
    if n < 20:
        return wr * (n / 20.0) - 30.0
    dd_pen = dd / max(abs(pnl) + 8000.0, 1.0)
    return wr * 2.2 + min(pf, 3.0) * 22.0 + (pnl / 6000.0) - dd_pen * 8.0 + min(n, 80) * 0.1


def slice_frac(c, a, b):
    n = len(c); i = int(n * a); j = max(i + 1, int(n * b))
    return c.iloc[i:j].reset_index(drop=True)


def main():
    from trading_shared.strategies.scalping_desk.constants import INSTRUMENTS
    lot = int(INSTRUMENTS["nifty50"]["lot_size"])
    payload = get_candles()
    candles = payload["df"]
    base = baseline()

    cands: list[tuple[str, dict[str, Any]]] = [("baseline", dict(base))]

    def add(label, **kw):
        r = deepcopy(base); r.update(kw); cands.append((label, r))

    add("pad_0.003", smc_orb_pad_pct=0.003)
    add("or_45_90", smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True)
    add("vol_1.35", volume_min=1.35)
    add(
        "pad003_or4590",
        smc_orb_pad_pct=0.003,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
    )
    add(
        "promo",
        smc_orb_pad_pct=0.003,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        volume_min=1.25,
        max_hold_bars=6,
        smc_min_bars_between=5,
    )
    add(
        "promo_wr",
        smc_orb_pad_pct=0.003,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        volume_min=1.35,
        smc_orb_rsi_enabled=True,
        smc_orb_rsi_call_min=48, smc_orb_rsi_call_max=68,
        smc_orb_rsi_put_min=32, smc_orb_rsi_put_max=52,
        max_hold_bars=6,
        smc_min_bars_between=5,
    )

    ranked = []
    print("=== Lean verify scan_every=1 ===", flush=True)
    for label, params in cands:
        m = metrics(run_bt(candles, lot, params))
        sc = round(score(m), 3)
        ranked.append({"label": label, "metrics": m, "score": sc, "params": params})
        print(
            f"  {label:20s} n={m['trades']:3d} WR={m['win_rate']:6.2f}% "
            f"PnL={m['pnl']:10.2f} PF={m['profit_factor']:5.2f} DD={m['max_dd']:10.2f} sc={sc:.2f}",
            flush=True,
        )
    ranked.sort(key=lambda r: r["score"], reverse=True)
    bm = next(r for r in ranked if r["label"] == "baseline")

    def ok(r):
        m = r["metrics"]
        if m["trades"] < 20:
            return False
        return (
            (m["pnl"] > bm["metrics"]["pnl"] and m["win_rate"] >= bm["metrics"]["win_rate"] - 1.5)
            or (m["win_rate"] >= bm["metrics"]["win_rate"] + 1.5 and m["pnl"] > bm["metrics"]["pnl"] * 0.8)
        )

    pool = [r for r in ranked if ok(r)] or [bm]
    best = max(pool, key=lambda r: (r["score"], r["metrics"]["win_rate"], r["metrics"]["pnl"]))

    print("\n=== Walk-forward ===", flush=True)
    wf = {}
    for name, params in (("baseline", bm["params"]), ("best", best["params"])):
        parts = {}
        for part, a, b in (("train", 0.0, 0.6), ("validate", 0.6, 0.8), ("test", 0.8, 1.0)):
            m = metrics(run_bt(slice_frac(candles, a, b), lot, params))
            parts[part] = m
            print(f"  {name}/{part}: n={m['trades']} WR={m['win_rate']}% PnL={m['pnl']} PF={m['profit_factor']}", flush=True)
        wf[name] = parts

    b_oos = wf["baseline"]["validate"]["pnl"] + wf["baseline"]["test"]["pnl"]
    best_oos = wf["best"]["validate"]["pnl"] + wf["best"]["test"]["pnl"]
    promote = best["label"] != "baseline" and (
        best["metrics"]["pnl"] > bm["metrics"]["pnl"] or best["metrics"]["win_rate"] > bm["metrics"]["win_rate"]
    ) and best_oos >= b_oos - 20000

    promote_params = dict(best["params"])
    promote_params["smc_entry_scan_every"] = 2
    promote_params["smc_max_bars"] = 15000

    report = {
        "strategy": STRATEGY_CODE,
        "from_date": payload.get("from_date"),
        "to_date": payload.get("to_date"),
        "source": payload.get("source"),
        "bars": len(candles),
        "baseline": {"metrics": bm["metrics"], "score": bm["score"]},
        "top": [{"label": r["label"], "metrics": r["metrics"], "score": r["score"]} for r in ranked],
        "selected": {
            "label": best["label"], "metrics": best["metrics"], "score": best["score"],
            "params": best["params"], "promote_params": promote_params,
            "promote": promote, "oos_pnl": best_oos, "baseline_oos_pnl": b_oos,
        },
        "walk_forward": wf,
    }
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    print(
        f"\nPROMOTE={promote} label={best['label']} "
        f"WR {bm['metrics']['win_rate']}->{best['metrics']['win_rate']} "
        f"PnL {bm['metrics']['pnl']}->{best['metrics']['pnl']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
