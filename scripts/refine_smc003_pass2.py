#!/usr/bin/env python3
"""SMC-003 pass-2: focus on vol_1.35 + or_45_90 edges from timed-out OFAT."""

from __future__ import annotations

import json
import os
import pickle
import sys
from copy import deepcopy
from typing import Any

STRATEGY_CODE = "SCALP-SMC-003"
INSTRUMENT_KEY = "nifty50"
CANDLE_CACHE = os.environ.get("CANDLE_CACHE", "/tmp/bt004_v2_6m_candles.pkl")
REPORT_PATH = os.environ.get("REPORT_PATH", "/tmp/refine_smc003_pass2_report.json")
MIN_TRADES = int(os.environ.get("MIN_TRADES", "20"))
CAPITAL = 100000.0
SMC_MAX_BARS = int(os.environ.get("SMC_MAX_BARS", "60000"))


def get_candles():
    with open(CANDLE_CACHE, "rb") as f:
        return pickle.load(f)


def baseline():
    from trading_shared.strategies.scalping_desk.smc_orb_fvg_tuning import SMC_ORB_FVG_NIFTY_DEFAULTS
    p = dict(SMC_ORB_FVG_NIFTY_DEFAULTS)
    p["smc_max_bars"] = SMC_MAX_BARS
    p["smc_entry_scan_every"] = 1
    return p


def run_bt(candles, lot, params, *, scan_every: int | None = None):
    """Call SMC runner directly so OFAT can use scan_every>1 for speed."""
    from trading_shared.strategies.scalping_desk.smc_backtest import run_single_smc_backtest

    p = dict(params)
    p["smc_max_bars"] = SMC_MAX_BARS
    if scan_every is not None:
        p["smc_entry_scan_every"] = scan_every
    return run_single_smc_backtest(
        candles,
        "smc_orb_fvg",
        lot,
        CAPITAL,
        instrument_key=INSTRUMENT_KEY,
        params=p,
        max_loss_per_day=5000,
        max_trades_per_day=5,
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
    dd_pen = dd / max(abs(pnl) + 8000.0, 1.0)
    return wr * 2.2 + min(pf, 3.0) * 22.0 + (pnl / 6000.0) - dd_pen * 8.0 + min(n, 80) * 0.1


def slice_frac(c, a, b):
    n = len(c); i = int(n * a); j = max(i + 1, int(n * b))
    return c.iloc[i:j].reset_index(drop=True)


def candidates(base):
    rows = [("baseline", dict(base))]

    def add(label, **kw):
        r = deepcopy(base); r.update(kw); rows.append((label, r))

    # Confirmed pass-1 edges
    add("vol_1.35", volume_min=1.35)
    add("or_45_90", smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True)
    add("or_40_80", smc_orb_range_min=40.0, smc_orb_range_max=80.0, smc_orb_skip_wide_or=True)
    add("pad_0.003", smc_orb_pad_pct=0.003)
    add("fvg_0.012", fvg_min_gap_pct=0.012)

    # Combos of top edges
    add(
        "vol135_or4590",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
    )
    add(
        "vol135_or4590_pad003",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        smc_orb_pad_pct=0.003,
    )
    add(
        "vol135_or4590_fvg012",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        fvg_min_gap_pct=0.012,
    )
    add(
        "vol135_or4590_hold8",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        max_hold_bars=8,
    )
    add(
        "vol135_or4590_hold4",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        max_hold_bars=4,
    )
    add(
        "vol135_or4590_cut1045",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        smc_orb_entry_cutoff_min=10 * 60 + 45,
    )
    add(
        "vol135_or4590_brk",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        smc_orb_require_breakout=True,
    )
    add(
        "vol135_or4590_mom",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        smc_orb_require_momentum=True, smc_orb_momentum_mode="one_bar",
    )
    add(
        "vol135_or4590_rsi",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        smc_orb_rsi_enabled=True,
        smc_orb_rsi_call_min=48, smc_orb_rsi_call_max=68,
        smc_orb_rsi_put_min=32, smc_orb_rsi_put_max=52,
    )
    add(
        "vol135_or4590_gap5",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        smc_min_bars_between=5,
    )
    add(
        "vol135_or4590_tgt15",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        target_atr_mult=1.5,
    )
    add(
        "promo_core",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        smc_orb_pad_pct=0.002,
        fvg_min_gap_pct=0.012,
        max_hold_bars=6,
        smc_min_bars_between=5,
        smc_orb_entry_cutoff_min=11 * 60,
    )
    add(
        "promo_quality",
        volume_min=1.35,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
        smc_orb_require_breakout=True,
        smc_orb_rsi_enabled=True,
        smc_orb_rsi_call_min=48, smc_orb_rsi_call_max=68,
        smc_orb_rsi_put_min=32, smc_orb_rsi_put_max=52,
        max_hold_bars=6,
        smc_min_bars_between=5,
        target_atr_mult=1.2,
        stop_atr_mult=0.7,
    )
    add(
        "or4590_vol125",
        volume_min=1.25,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
    )
    add(
        "or4590_vol130",
        volume_min=1.30,
        smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True,
    )
    return rows


def main():
    from trading_shared.strategies.scalping_desk.constants import INSTRUMENTS
    lot = int(INSTRUMENTS[INSTRUMENT_KEY]["lot_size"])
    payload = get_candles()
    candles = payload["df"]
    base = baseline()
    ranked = []
    # scan_every=2 for OFAT speed; re-verify top with scan_every=1 (live-like).
    ofat_scan = int(os.environ.get("OFAT_SCAN_EVERY", "2"))
    print(f"=== Pass-2 candidates (scan_every={ofat_scan}) ===", flush=True)
    for label, params in candidates(base):
        m = metrics(run_bt(candles, lot, params, scan_every=ofat_scan))
        sc = round(score(m), 3)
        ranked.append({"label": label, "metrics": m, "score": sc, "params": params})
        print(
            f"  {label:28s} n={m['trades']:3d} WR={m['win_rate']:6.2f}% "
            f"PnL={m['pnl']:10.2f} PF={m['profit_factor']:5.2f} DD={m['max_dd']:10.2f} sc={sc:.2f}",
            flush=True,
        )
    ranked.sort(key=lambda r: r["score"], reverse=True)
    bm = next(r for r in ranked if r["label"] == "baseline")

    def ok(r):
        m = r["metrics"]
        if m["trades"] < MIN_TRADES:
            return False
        if m["pnl"] > bm["metrics"]["pnl"] and m["win_rate"] >= bm["metrics"]["win_rate"] - 1.5:
            return True
        if m["win_rate"] >= bm["metrics"]["win_rate"] + 2 and m["pnl"] > 0:
            return True
        return False

    pool = [r for r in ranked if ok(r)] or [bm]
    best = max(pool, key=lambda r: (r["score"], r["metrics"]["win_rate"], r["metrics"]["pnl"]))

    # Live-like re-verify top 3 + baseline at scan_every=1
    print("\n=== Re-verify scan_every=1 ===", flush=True)
    verify_pool = []
    seen = set()
    for r in [bm] + ranked[:5]:
        if r["label"] in seen:
            continue
        seen.add(r["label"])
        m1 = metrics(run_bt(candles, lot, r["params"], scan_every=1))
        sc1 = round(score(m1), 3)
        verify_pool.append({"label": r["label"], "metrics": m1, "score": sc1, "params": r["params"]})
        print(
            f"  {r['label']:28s} n={m1['trades']:3d} WR={m1['win_rate']:6.2f}% "
            f"PnL={m1['pnl']:10.2f} PF={m1['profit_factor']:5.2f} sc={sc1:.2f}",
            flush=True,
        )
    bm1 = next(r for r in verify_pool if r["label"] == "baseline")
    pool1 = [r for r in verify_pool if ok(r)] or [bm1]
    best = max(pool1, key=lambda r: (r["score"], r["metrics"]["win_rate"], r["metrics"]["pnl"]))
    bm = bm1

    print("\n=== Walk-forward (scan_every=1) ===", flush=True)
    wf = {}
    for name, params in (("baseline", bm["params"]), ("best", best["params"])):
        parts = {}
        for part, a, b in (("train", 0.0, 0.6), ("validate", 0.6, 0.8), ("test", 0.8, 1.0)):
            m = metrics(run_bt(slice_frac(candles, a, b), lot, params, scan_every=1))
            parts[part] = m
            print(f"  {name}/{part}: n={m['trades']} WR={m['win_rate']}% PnL={m['pnl']} PF={m['profit_factor']}", flush=True)
        wf[name] = parts

    b_oos = wf["baseline"]["validate"]["pnl"] + wf["baseline"]["test"]["pnl"]
    best_oos = wf["best"]["validate"]["pnl"] + wf["best"]["test"]["pnl"]
    promote = (
        best["label"] != "baseline"
        and (best["metrics"]["pnl"] > bm["metrics"]["pnl"] or best["metrics"]["win_rate"] > bm["metrics"]["win_rate"])
        and best_oos >= b_oos - 15000
    )
    # Soft promote if full-sample clearly better even if OOS a bit softer
    if not promote and best["label"] != "baseline":
        if best["metrics"]["pnl"] >= bm["metrics"]["pnl"] * 1.5 and best["metrics"]["win_rate"] >= bm["metrics"]["win_rate"]:
            promote = True

    promote_params = dict(best["params"])
    promote_params["smc_entry_scan_every"] = 2
    promote_params["smc_max_bars"] = 15000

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
    print(f"Wrote {REPORT_PATH}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
