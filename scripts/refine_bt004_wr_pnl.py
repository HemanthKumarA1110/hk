#!/usr/bin/env python3
"""Refine SCALP-BT-004 for higher WR + PnL on 6m Angel One cache.

Starts from live V1 defaults. Tests selective quality filters (not stacked V2),
combines non-conflicting winners, walk-forward validates, writes recommended params.
"""

from __future__ import annotations

import json
import os
import pickle
import sys
from copy import deepcopy
from typing import Any

STRATEGY_CODE = "SCALP-BT-004"
INSTRUMENT_KEY = "nifty50"
CANDLE_CACHE = os.environ.get("CANDLE_CACHE", "/tmp/bt004_v2_6m_candles.pkl")
REPORT_PATH = os.environ.get("REPORT_PATH", "/tmp/refine_bt004_wr_pnl_report.json")
MIN_TRADES = int(os.environ.get("MIN_TRADES", "12"))
MAX_BARS = int(os.environ.get("MAX_BACKTEST_BARS", "60000"))
CAPITAL = float(os.environ.get("BACKTEST_CAPITAL", "100000"))
MAX_LOSS = float(os.environ.get("MAX_LOSS_PER_DAY", "5000"))
MAX_TRADES = int(os.environ.get("MAX_TRADES_PER_DAY", "5"))


def _patch() -> None:
    import trading_shared.strategies.scalping_desk.backtest as bt

    bt.MAX_BACKTEST_BARS = MAX_BARS


def get_candles():
    with open(CANDLE_CACHE, "rb") as f:
        p = pickle.load(f)
    print(
        f"Loaded {CANDLE_CACHE}: bars={len(p['df']):,} source={p.get('source')} "
        f"{p.get('from_date')}->{p.get('to_date')}",
        flush=True,
    )
    return p["df"], p.get("source"), p.get("from_date"), p.get("to_date")


def v1() -> dict[str, Any]:
    from trading_shared.strategies.scalping_desk.orb_breakout_tuning import ORB_BREAKOUT_NIFTY_DEFAULTS

    return dict(ORB_BREAKOUT_NIFTY_DEFAULTS)


def run_bt(candles, lot: int, orb: dict[str, Any]) -> dict[str, Any]:
    from trading_shared.strategies.scalping_desk.backtest import run_strategy_backtest

    return run_strategy_backtest(
        candles,
        "1m",
        lot,
        CAPITAL,
        strategy_code=STRATEGY_CODE,
        instrument_key=INSTRUMENT_KEY,
        params={"orb_breakout": orb},
        max_loss_per_day=MAX_LOSS,
        max_trades_per_day=MAX_TRADES,
    )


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
    return {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / n * 100, 2) if n else 0.0,
        "pnl": round(pnl, 2),
        "profit_factor": pf,
        "expectancy": round(pnl / n, 2) if n else 0.0,
        "max_dd": round(dd, 2),
    }


def score_wr_pnl(m: dict[str, Any]) -> float:
    """WR-primary with profit/PF reward and DD / sample penalties."""
    n = int(m.get("trades") or 0)
    wr = float(m.get("win_rate") or 0)
    pf = float(m.get("profit_factor") or 0)
    pnl = float(m.get("pnl") or 0)
    dd = float(m.get("max_dd") or 0)
    if n < MIN_TRADES:
        return wr * (n / max(MIN_TRADES, 1)) - 40.0
    # Prefer higher WR, then PF/PnL; punish huge DD relative to PnL.
    dd_pen = dd / max(abs(pnl) + 5000.0, 1.0)
    return (
        wr * 2.4
        + min(pf, 2.8) * 22.0
        + (pnl / 6000.0)
        - dd_pen * 8.0
        + min(n, 60) * 0.15
    )


def slice_frac(candles, a: float, b: float):
    n = len(candles)
    i = int(n * a)
    j = max(i + 1, int(n * b))
    return candles.iloc[i:j].reset_index(drop=True)


def candidates(base: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    rows: list[tuple[str, dict[str, Any]]] = [("v1", dict(base))]

    def add(label: str, **kw):
        row = deepcopy(base)
        row.update(kw)
        rows.append((label, row))

    # Quality filters — one at a time
    add("close_outside", orb_require_close_outside=True)
    add("ema_slope", orb_require_ema_slope=True, orb_ema_slope_bars=3)
    add("rsi_slope", orb_require_rsi_slope=True)
    add("vwap_side", orb_require_vwap=True)
    add("vwap_ext_1.5", orb_max_vwap_dist_atr=1.5)
    add("vwap_ext_2.0", orb_max_vwap_dist_atr=2.0)
    add("body_0.4", orb_min_body_pct=0.40)
    add("body_0.5", orb_min_body_pct=0.50)

    # OR band
    add("or_50_75", orb_or_range_min=50.0, orb_or_range_max=75.0)
    add("or_40_70", orb_or_range_min=40.0, orb_or_range_max=70.0)
    add("or_50_80", orb_or_range_min=50.0, orb_or_range_max=80.0)
    add("or_55_85", orb_or_range_min=55.0, orb_or_range_max=85.0)

    # Buffer / volume / momentum
    add("buf_3pt", orb_buffer_pct=1.25e-4)
    add("buf_5pt", orb_buffer_pct=2.07e-4)
    add("buf_atr_0.10", orb_buffer_pct=0.0, orb_buffer_atr_mult=0.10)
    add("vol_1.20", orb_vol_min=1.20)
    add("vol_1.25", orb_vol_min=1.25)
    add("vol_1.30", orb_vol_min=1.30)
    add("mom_0.30", orb_momentum_atr_mult=0.30)
    add("mom_0.35", orb_momentum_atr_mult=0.35)
    add("mom_0.40", orb_momentum_atr_mult=0.40)

    # RSI
    add("rsi_call_54_68", orb_rsi_call_min=54, orb_rsi_call_max=68)
    add("rsi_call_55_70", orb_rsi_call_min=55, orb_rsi_call_max=70)
    add("rsi_call_52_70", orb_rsi_call_min=52, orb_rsi_call_max=70)
    add("rsi_put_30_44", orb_rsi_put_min=30, orb_rsi_put_max=44)
    add("rsi_put_34_46", orb_rsi_put_min=34, orb_rsi_put_max=46)
    add("rsi_put_28_42", orb_rsi_put_min=28, orb_rsi_put_max=42)

    # Risk / hold
    add("sl5_tp12", orb_stop_pts=5.0, orb_target_pts=12.0)
    add("sl5_tp10", orb_stop_pts=5.0, orb_target_pts=10.0)
    add("sl6_tp15", orb_stop_pts=6.0, orb_target_pts=15.0)
    add("sl7_tp14", orb_stop_pts=7.0, orb_target_pts=14.0)
    add("sl_atr_0.7_1.8", orb_stop_atr_mult=0.7, orb_target_sl_mult=1.8)
    add("sl_atr_0.8_2.0", orb_stop_atr_mult=0.8, orb_target_sl_mult=2.0)
    add("hold_8", orb_max_hold_bars=8)
    add("hold_12", orb_max_hold_bars=12)

    # EMA
    add("ema_9_21", orb_ema_fast=9, orb_ema_slow=21)
    add("ema_8_21", orb_ema_fast=8, orb_ema_slow=21)
    add("sep_0.02", orb_min_separation_pct=0.02)
    add("sep_0.03", orb_min_separation_pct=0.03)

    # Hand-crafted combos from prior evidence
    add(
        "combo_quality_a",
        orb_require_close_outside=True,
        orb_vol_min=1.20,
        orb_momentum_atr_mult=0.30,
        orb_or_range_min=50.0,
        orb_or_range_max=75.0,
    )
    add(
        "combo_quality_b",
        orb_require_close_outside=True,
        orb_require_ema_slope=True,
        orb_max_vwap_dist_atr=2.0,
        orb_vol_min=1.20,
        orb_rsi_call_min=54,
        orb_rsi_call_max=68,
        orb_rsi_put_min=30,
        orb_rsi_put_max=44,
    )
    add(
        "combo_quality_c",
        orb_require_close_outside=True,
        orb_vol_min=1.25,
        orb_momentum_atr_mult=0.35,
        orb_buffer_pct=0.0,
        orb_buffer_atr_mult=0.10,
        orb_stop_pts=5.0,
        orb_target_pts=12.0,
        orb_or_range_min=50.0,
        orb_or_range_max=80.0,
        orb_min_body_pct=0.40,
    )
    add(
        "combo_wr_focus",
        orb_require_close_outside=True,
        orb_require_rsi_slope=True,
        orb_vol_min=1.25,
        orb_momentum_atr_mult=0.35,
        orb_or_range_min=50.0,
        orb_or_range_max=75.0,
        orb_rsi_call_min=54,
        orb_rsi_call_max=68,
        orb_rsi_put_min=30,
        orb_rsi_put_max=44,
        orb_stop_pts=5.0,
        orb_target_pts=12.0,
        orb_max_hold_bars=8,
        orb_min_body_pct=0.40,
    )
    add(
        "combo_pnl_focus",
        orb_require_close_outside=True,
        orb_vol_min=1.20,
        orb_momentum_atr_mult=0.30,
        orb_or_range_min=45.0,
        orb_or_range_max=80.0,
        orb_stop_pts=6.0,
        orb_target_pts=15.0,
        orb_max_hold_bars=12,
        orb_max_vwap_dist_atr=2.0,
    )
    return rows


def combine_winners(base: dict[str, Any], ranked: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    v1_score = next(r["score"] for r in ranked if r["label"] == "v1")
    # Single-factor only (label has no 'combo_')
    factor_map = {
        "close_outside": {"orb_require_close_outside": True},
        "ema_slope": {"orb_require_ema_slope": True, "orb_ema_slope_bars": 3},
        "rsi_slope": {"orb_require_rsi_slope": True},
        "vwap_side": {"orb_require_vwap": True},
        "vwap_ext_1.5": {"orb_max_vwap_dist_atr": 1.5},
        "vwap_ext_2.0": {"orb_max_vwap_dist_atr": 2.0},
        "body_0.4": {"orb_min_body_pct": 0.40},
        "body_0.5": {"orb_min_body_pct": 0.50},
        "or_50_75": {"orb_or_range_min": 50.0, "orb_or_range_max": 75.0},
        "or_40_70": {"orb_or_range_min": 40.0, "orb_or_range_max": 70.0},
        "or_50_80": {"orb_or_range_min": 50.0, "orb_or_range_max": 80.0},
        "or_55_85": {"orb_or_range_min": 55.0, "orb_or_range_max": 85.0},
        "buf_3pt": {"orb_buffer_pct": 1.25e-4, "orb_buffer_atr_mult": 0.0},
        "buf_5pt": {"orb_buffer_pct": 2.07e-4, "orb_buffer_atr_mult": 0.0},
        "buf_atr_0.10": {"orb_buffer_pct": 0.0, "orb_buffer_atr_mult": 0.10},
        "vol_1.20": {"orb_vol_min": 1.20},
        "vol_1.25": {"orb_vol_min": 1.25},
        "vol_1.30": {"orb_vol_min": 1.30},
        "mom_0.30": {"orb_momentum_atr_mult": 0.30},
        "mom_0.35": {"orb_momentum_atr_mult": 0.35},
        "mom_0.40": {"orb_momentum_atr_mult": 0.40},
        "rsi_call_54_68": {"orb_rsi_call_min": 54, "orb_rsi_call_max": 68},
        "rsi_call_55_70": {"orb_rsi_call_min": 55, "orb_rsi_call_max": 70},
        "rsi_call_52_70": {"orb_rsi_call_min": 52, "orb_rsi_call_max": 70},
        "rsi_put_30_44": {"orb_rsi_put_min": 30, "orb_rsi_put_max": 44},
        "rsi_put_34_46": {"orb_rsi_put_min": 34, "orb_rsi_put_max": 46},
        "rsi_put_28_42": {"orb_rsi_put_min": 28, "orb_rsi_put_max": 42},
        "sl5_tp12": {"orb_stop_pts": 5.0, "orb_target_pts": 12.0, "orb_stop_atr_mult": 0.0},
        "sl5_tp10": {"orb_stop_pts": 5.0, "orb_target_pts": 10.0, "orb_stop_atr_mult": 0.0},
        "sl6_tp15": {"orb_stop_pts": 6.0, "orb_target_pts": 15.0, "orb_stop_atr_mult": 0.0},
        "sl7_tp14": {"orb_stop_pts": 7.0, "orb_target_pts": 14.0, "orb_stop_atr_mult": 0.0},
        "sl_atr_0.7_1.8": {"orb_stop_atr_mult": 0.7, "orb_target_sl_mult": 1.8},
        "sl_atr_0.8_2.0": {"orb_stop_atr_mult": 0.8, "orb_target_sl_mult": 2.0},
        "hold_8": {"orb_max_hold_bars": 8},
        "hold_12": {"orb_max_hold_bars": 12},
        "ema_9_21": {"orb_ema_fast": 9, "orb_ema_slow": 21},
        "ema_8_21": {"orb_ema_fast": 8, "orb_ema_slow": 21},
        "sep_0.02": {"orb_min_separation_pct": 0.02},
        "sep_0.03": {"orb_min_separation_pct": 0.03},
    }
    # Groups that conflict — keep best in group
    groups = {
        "or": ["or_50_75", "or_40_70", "or_50_80", "or_55_85"],
        "buf": ["buf_3pt", "buf_5pt", "buf_atr_0.10"],
        "vol": ["vol_1.20", "vol_1.25", "vol_1.30"],
        "mom": ["mom_0.30", "mom_0.35", "mom_0.40"],
        "rsi_call": ["rsi_call_54_68", "rsi_call_55_70", "rsi_call_52_70"],
        "rsi_put": ["rsi_put_30_44", "rsi_put_34_46", "rsi_put_28_42"],
        "risk": ["sl5_tp12", "sl5_tp10", "sl6_tp15", "sl7_tp14", "sl_atr_0.7_1.8", "sl_atr_0.8_2.0"],
        "hold": ["hold_8", "hold_12"],
        "ema": ["ema_9_21", "ema_8_21"],
        "sep": ["sep_0.02", "sep_0.03"],
        "vwap_ext": ["vwap_ext_1.5", "vwap_ext_2.0"],
        "body": ["body_0.4", "body_0.5"],
        "close": ["close_outside"],
        "ema_sl": ["ema_slope"],
        "rsi_sl": ["rsi_slope"],
        "vwap": ["vwap_side"],
    }
    by_label = {r["label"]: r for r in ranked}
    picked: dict[str, str] = {}
    for g, labels in groups.items():
        best_l = None
        best_s = v1_score
        for lab in labels:
            row = by_label.get(lab)
            if not row:
                continue
            if row["score"] > best_s and row["metrics"]["trades"] >= MIN_TRADES:
                # Also require WR or PnL not worse than v1 by much
                v1m = by_label["v1"]["metrics"]
                if row["metrics"]["win_rate"] + 0.5 < v1m["win_rate"] and row["metrics"]["pnl"] < v1m["pnl"]:
                    continue
                best_l, best_s = lab, row["score"]
        if best_l:
            picked[g] = best_l

    combined = deepcopy(base)
    applied = {}
    for g, lab in picked.items():
        tweaks = factor_map[lab]
        combined.update(tweaks)
        applied[g] = {"label": lab, "tweaks": tweaks}
    return combined, applied


def main() -> int:
    _patch()
    from trading_shared.strategies.scalping_desk.constants import INSTRUMENTS

    lot = int(INSTRUMENTS[INSTRUMENT_KEY]["lot_size"])
    candles, source, from_date, to_date = get_candles()
    base = v1()

    ranked = []
    print("=== Candidate scan ===", flush=True)
    for label, params in candidates(base):
        m = metrics(run_bt(candles, lot, params))
        sc = round(score_wr_pnl(m), 3)
        ranked.append({"label": label, "metrics": m, "score": sc, "params": params})
        print(
            f"  {label:22s} n={m['trades']:3d} WR={m['win_rate']:6.2f}% "
            f"PnL={m['pnl']:10.2f} PF={m['profit_factor']:5.2f} DD={m['max_dd']:10.2f} sc={sc:.2f}",
            flush=True,
        )
    ranked.sort(key=lambda r: r["score"], reverse=True)

    combined, applied = combine_winners(base, ranked)
    m_c = metrics(run_bt(candles, lot, combined))
    sc_c = round(score_wr_pnl(m_c), 3)
    print(
        f"\n=== Combined applied={json.dumps(applied, default=str)} ===\n"
        f"  combined n={m_c['trades']} WR={m_c['win_rate']}% PnL={m_c['pnl']} "
        f"PF={m_c['profit_factor']} sc={sc_c}",
        flush=True,
    )
    ranked.append({"label": "combined", "metrics": m_c, "score": sc_c, "params": combined})

    # Pick best among v1 / top 5 / combined with enough trades and WR>=v1-1 or PnL>v1
    v1m = next(r for r in ranked if r["label"] == "v1")
    pool = [r for r in ranked if r["metrics"]["trades"] >= MIN_TRADES]
    # Prefer candidates that beat v1 on (WR and PnL) or big score lift with WR not collapsing
    def acceptable(r):
        m = r["metrics"]
        if m["trades"] < MIN_TRADES:
            return False
        if m["win_rate"] >= v1m["metrics"]["win_rate"] - 1.0 and m["pnl"] >= v1m["metrics"]["pnl"] * 0.9:
            return True
        if m["win_rate"] >= v1m["metrics"]["win_rate"] + 2.0 and m["pnl"] > 0:
            return True
        if m["pnl"] >= v1m["metrics"]["pnl"] * 1.15 and m["win_rate"] >= v1m["metrics"]["win_rate"] - 3.0:
            return True
        return r["label"] == "v1"

    pool = [r for r in pool if acceptable(r)] or [v1m]
    best = max(pool, key=lambda r: r["score"])
    print(f"\nSelected: {best['label']} score={best['score']}", flush=True)

    # Walk-forward gate: reject if validate WR collapses badly or both val+test PnL negative vs v1
    print("\n=== Walk-forward 60/20/20 ===", flush=True)
    wf = {}
    for name, params in (("v1", v1m["params"]), ("best", best["params"])):
        parts = {}
        for part, a, b in (("train", 0.0, 0.6), ("validate", 0.6, 0.8), ("test", 0.8, 1.0)):
            m = metrics(run_bt(slice_frac(candles, a, b), lot, params))
            parts[part] = m
            print(f"  {name}/{part}: n={m['trades']} WR={m['win_rate']}% PnL={m['pnl']} PF={m['profit_factor']}", flush=True)
        wf[name] = parts

    # If best fails WF badly, fall back to best hand combo that passes, else v1
    def wf_ok(parts, baseline_parts):
        bv, bt = baseline_parts["validate"], baseline_parts["test"]
        v, t = parts["validate"], parts["test"]
        # Need some trades on validate or test
        if v["trades"] + t["trades"] < max(6, MIN_TRADES // 2):
            return False
        # Don't accept if both OOS legs lose more than baseline
        if v["pnl"] + t["pnl"] < (bv["pnl"] + bt["pnl"]) - 5000:
            return False
        if v["win_rate"] + 8 < bv["win_rate"] and t["win_rate"] + 8 < bt["win_rate"]:
            return False
        return True

    final = best
    if best["label"] != "v1" and not wf_ok(wf["best"], wf["v1"]):
        print("Best failed walk-forward gate — scanning top combos…", flush=True)
        fallback = v1m
        for r in ranked:
            if not r["label"].startswith("combo_") and r["label"] not in ("combined",):
                if r["label"] != "v1":
                    continue
            if r["metrics"]["trades"] < MIN_TRADES:
                continue
            parts = {}
            for part, a, b in (("train", 0.0, 0.6), ("validate", 0.6, 0.8), ("test", 0.8, 1.0)):
                parts[part] = metrics(run_bt(slice_frac(candles, a, b), lot, r["params"]))
            if wf_ok(parts, wf["v1"]) and score_wr_pnl(r["metrics"]) > score_wr_pnl(fallback["metrics"]):
                fallback = {**r, "wf": parts}
                wf["best"] = parts
        final = fallback
        print(f"Fallback selected: {final['label']}", flush=True)

    promote = final["label"] != "v1" and (
        final["metrics"]["win_rate"] > v1m["metrics"]["win_rate"]
        or final["metrics"]["pnl"] > v1m["metrics"]["pnl"]
    )

    report = {
        "strategy": STRATEGY_CODE,
        "source": source,
        "from_date": from_date,
        "to_date": to_date,
        "bars": len(candles),
        "v1": {"metrics": v1m["metrics"], "score": v1m["score"], "params": v1m["params"]},
        "top": [{"label": r["label"], "metrics": r["metrics"], "score": r["score"]} for r in ranked[:12]],
        "combined_applied": applied,
        "combined_metrics": m_c,
        "selected": {
            "label": final["label"],
            "metrics": final["metrics"],
            "score": final["score"],
            "params": final["params"],
            "promote": promote,
        },
        "walk_forward": wf,
    }
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"\nWrote {REPORT_PATH}", flush=True)
    print(
        f"PROMOTE={promote} label={final['label']} "
        f"WR {v1m['metrics']['win_rate']}->{final['metrics']['win_rate']} "
        f"PnL {v1m['metrics']['pnl']}->{final['metrics']['pnl']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
