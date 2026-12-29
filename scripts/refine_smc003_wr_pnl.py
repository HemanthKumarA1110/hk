#!/usr/bin/env python3
"""Refine SCALP-SMC-003 (SMC ORB+FVG) for higher WR + PnL on 6m Angel One cache."""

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
REPORT_PATH = os.environ.get("REPORT_PATH", "/tmp/refine_smc003_wr_pnl_report.json")
MIN_TRADES = int(os.environ.get("MIN_TRADES", "8"))
CAPITAL = float(os.environ.get("BACKTEST_CAPITAL", "100000"))
MAX_LOSS = float(os.environ.get("MAX_LOSS_PER_DAY", "5000"))
MAX_TRADES = int(os.environ.get("MAX_TRADES_PER_DAY", "5"))
SMC_MAX_BARS = int(os.environ.get("SMC_MAX_BARS", "60000"))


def get_candles():
    with open(CANDLE_CACHE, "rb") as f:
        p = pickle.load(f)
    print(
        f"Loaded {CANDLE_CACHE}: bars={len(p['df']):,} source={p.get('source')} "
        f"{p.get('from_date')}->{p.get('to_date')}",
        flush=True,
    )
    return p["df"], p.get("source"), p.get("from_date"), p.get("to_date")


def baseline() -> dict[str, Any]:
    from trading_shared.strategies.scalping_desk.smc_orb_fvg_tuning import SMC_ORB_FVG_NIFTY_DEFAULTS

    p = dict(SMC_ORB_FVG_NIFTY_DEFAULTS)
    p["smc_max_bars"] = SMC_MAX_BARS
    p["smc_entry_scan_every"] = 1  # match live stream
    return p


def run_bt(candles, lot: int, params: dict[str, Any]) -> dict[str, Any]:
    from trading_shared.strategies.scalping_desk.backtest import run_strategy_backtest

    p = dict(params)
    p["smc_max_bars"] = SMC_MAX_BARS
    return run_strategy_backtest(
        candles,
        "1m",
        lot,
        CAPITAL,
        strategy_code=STRATEGY_CODE,
        instrument_key=INSTRUMENT_KEY,
        params=p,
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
    n = int(m.get("trades") or 0)
    wr = float(m.get("win_rate") or 0)
    pf = float(m.get("profit_factor") or 0)
    pnl = float(m.get("pnl") or 0)
    dd = float(m.get("max_dd") or 0)
    if n < MIN_TRADES:
        return wr * (n / max(MIN_TRADES, 1)) - 40.0
    dd_pen = dd / max(abs(pnl) + 5000.0, 1.0)
    return wr * 2.2 + min(pf, 3.0) * 20.0 + (pnl / 5000.0) - dd_pen * 7.0 + min(n, 60) * 0.15


def slice_frac(candles, a: float, b: float):
    n = len(candles)
    i = int(n * a)
    j = max(i + 1, int(n * b))
    return candles.iloc[i:j].reset_index(drop=True)


def candidates(base: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    rows: list[tuple[str, dict[str, Any]]] = [("baseline", dict(base))]

    def add(label: str, **kw):
        row = deepcopy(base)
        row.update(kw)
        rows.append((label, row))

    # Volume / OR size
    add("vol_1.05", volume_min=1.05)
    add("vol_1.10", volume_min=1.10)
    add("vol_1.25", volume_min=1.25)
    add("vol_1.35", volume_min=1.35)
    add("or_min_30", smc_orb_range_min=30.0)
    add("or_min_50", smc_orb_range_min=50.0)
    add("or_min_60", smc_orb_range_min=60.0)
    add("or_40_80", smc_orb_range_min=40.0, smc_orb_range_max=80.0, smc_orb_skip_wide_or=True)
    add("or_45_90", smc_orb_range_min=45.0, smc_orb_range_max=90.0, smc_orb_skip_wide_or=True)
    add("or_50_100", smc_orb_range_min=50.0, smc_orb_range_max=100.0, smc_orb_skip_wide_or=True)

    # Pads / buffer / FVG
    add("pad_0.001", smc_orb_pad_pct=0.001)
    add("pad_0.0015", smc_orb_pad_pct=0.0015)
    add("pad_0.003", smc_orb_pad_pct=0.003)
    add("brk_pad_0.001", smc_orb_breakout_pad_pct=0.001)
    add("fvg_0.012", fvg_min_gap_pct=0.012)
    add("fvg_0.020", fvg_min_gap_pct=0.020)
    add("buf_0.05", entry_buffer_pct=0.05)
    add("buf_0.10", entry_buffer_pct=0.10)

    # Session window
    add("cut_1030", smc_orb_entry_cutoff_min=10 * 60 + 30)
    add("cut_1045", smc_orb_entry_cutoff_min=10 * 60 + 45)
    add("cut_1130", smc_orb_entry_cutoff_min=11 * 60 + 30)
    add("cut_1445", smc_orb_entry_cutoff_min=14 * 60 + 45)
    add("start_930", smc_orb_entry_start_min=9 * 60 + 30)

    # Path / requires
    add("req_breakout", smc_orb_require_breakout=True)
    add("req_fvg", smc_orb_require_fvg=True)
    add("req_mom", smc_orb_require_momentum=True, smc_orb_momentum_mode="one_bar")
    add("req_mom2", smc_orb_require_momentum=True, smc_orb_momentum_mode="two_bar")
    add("path_fvg_only", smc_orb_path_mode="fvg_only")
    add("path_mom_only", smc_orb_path_mode="mom_only", smc_orb_require_momentum=True, smc_orb_momentum_mode="one_bar")
    add("path_both", smc_orb_path_mode="fvg_and_mom", smc_orb_require_momentum=True, smc_orb_momentum_mode="one_bar")
    add("retest_close", smc_orb_fvg_retest_mode="close")
    add("bias_off", smc_orb_bias_mode="off")

    # RSI / reject
    add("rsi_on", smc_orb_rsi_enabled=True)
    add("rsi_on_slope", smc_orb_rsi_enabled=True, smc_orb_rsi_slope=True)
    add("rsi_tight", smc_orb_rsi_enabled=True, smc_orb_rsi_call_min=48, smc_orb_rsi_call_max=68,
        smc_orb_rsi_put_min=32, smc_orb_rsi_put_max=52)
    add("reject_body55", smc_orb_reject_body_min=0.55)
    add("reject_body60", smc_orb_reject_body_min=0.60)
    add("reject_body_only", smc_orb_reject_mode="body")
    add("ema_sep_0.02", smc_orb_ema_sep_pct=0.02)

    # Risk / hold / spacing
    add("hold_4", max_hold_bars=4)
    add("hold_8", max_hold_bars=8)
    add("hold_10", max_hold_bars=10)
    add("hold_12", max_hold_bars=12)
    add("stop_0.5", stop_atr_mult=0.5)
    add("stop_0.9", stop_atr_mult=0.9)
    add("stop_1.0", stop_atr_mult=1.0)
    add("tgt_0.8", target_atr_mult=0.8)
    add("tgt_1.2", target_atr_mult=1.2)
    add("tgt_1.5", target_atr_mult=1.5)
    add("trail_0.5", trailing_atr_mult=0.5)
    add("gap_5", smc_min_bars_between=5)
    add("gap_8", smc_min_bars_between=8)

    # Hand combos
    add(
        "combo_wr_a",
        volume_min=1.25,
        smc_orb_range_min=45.0,
        smc_orb_range_max=90.0,
        smc_orb_skip_wide_or=True,
        smc_orb_require_breakout=True,
        smc_orb_rsi_enabled=True,
        smc_orb_rsi_call_min=48,
        smc_orb_rsi_call_max=68,
        smc_orb_rsi_put_min=32,
        smc_orb_rsi_put_max=52,
        max_hold_bars=6,
        smc_min_bars_between=5,
    )
    add(
        "combo_wr_b",
        volume_min=1.20,
        smc_orb_pad_pct=0.0015,
        smc_orb_require_momentum=True,
        smc_orb_momentum_mode="one_bar",
        smc_orb_rsi_enabled=True,
        smc_orb_reject_body_min=0.55,
        max_hold_bars=8,
        stop_atr_mult=0.7,
        target_atr_mult=1.2,
        smc_orb_entry_cutoff_min=10 * 60 + 45,
    )
    add(
        "combo_pnl_a",
        volume_min=1.15,
        smc_orb_range_min=40.0,
        smc_orb_range_max=100.0,
        smc_orb_skip_wide_or=True,
        smc_orb_require_breakout=True,
        smc_orb_path_mode="fvg_or_mom",
        max_hold_bars=8,
        target_atr_mult=1.5,
        stop_atr_mult=0.7,
        smc_orb_entry_cutoff_min=11 * 60 + 30,
        smc_min_bars_between=3,
    )
    add(
        "combo_quality",
        volume_min=1.25,
        smc_orb_range_min=50.0,
        smc_orb_range_max=90.0,
        smc_orb_skip_wide_or=True,
        smc_orb_require_breakout=True,
        smc_orb_require_momentum=True,
        smc_orb_momentum_mode="one_bar",
        smc_orb_rsi_enabled=True,
        smc_orb_rsi_slope=True,
        smc_orb_pad_pct=0.0015,
        max_hold_bars=6,
        smc_min_bars_between=5,
        smc_orb_entry_cutoff_min=10 * 60 + 45,
    )
    return rows


def combine_winners(base: dict[str, Any], ranked: list[dict[str, Any]]) -> tuple[dict[str, Any], dict]:
    base_score = next(r["score"] for r in ranked if r["label"] == "baseline")
    by_label = {r["label"]: r for r in ranked}
    bm = by_label["baseline"]["metrics"]

    factor_map = {
        "vol_1.05": {"volume_min": 1.05},
        "vol_1.10": {"volume_min": 1.10},
        "vol_1.25": {"volume_min": 1.25},
        "vol_1.35": {"volume_min": 1.35},
        "or_min_30": {"smc_orb_range_min": 30.0},
        "or_min_50": {"smc_orb_range_min": 50.0},
        "or_min_60": {"smc_orb_range_min": 60.0},
        "or_40_80": {"smc_orb_range_min": 40.0, "smc_orb_range_max": 80.0, "smc_orb_skip_wide_or": True},
        "or_45_90": {"smc_orb_range_min": 45.0, "smc_orb_range_max": 90.0, "smc_orb_skip_wide_or": True},
        "or_50_100": {"smc_orb_range_min": 50.0, "smc_orb_range_max": 100.0, "smc_orb_skip_wide_or": True},
        "pad_0.001": {"smc_orb_pad_pct": 0.001},
        "pad_0.0015": {"smc_orb_pad_pct": 0.0015},
        "pad_0.003": {"smc_orb_pad_pct": 0.003},
        "brk_pad_0.001": {"smc_orb_breakout_pad_pct": 0.001},
        "fvg_0.012": {"fvg_min_gap_pct": 0.012},
        "fvg_0.020": {"fvg_min_gap_pct": 0.020},
        "buf_0.05": {"entry_buffer_pct": 0.05},
        "buf_0.10": {"entry_buffer_pct": 0.10},
        "cut_1030": {"smc_orb_entry_cutoff_min": 10 * 60 + 30},
        "cut_1045": {"smc_orb_entry_cutoff_min": 10 * 60 + 45},
        "cut_1130": {"smc_orb_entry_cutoff_min": 11 * 60 + 30},
        "cut_1445": {"smc_orb_entry_cutoff_min": 14 * 60 + 45},
        "start_930": {"smc_orb_entry_start_min": 9 * 60 + 30},
        "req_breakout": {"smc_orb_require_breakout": True},
        "req_fvg": {"smc_orb_require_fvg": True},
        "req_mom": {"smc_orb_require_momentum": True, "smc_orb_momentum_mode": "one_bar"},
        "req_mom2": {"smc_orb_require_momentum": True, "smc_orb_momentum_mode": "two_bar"},
        "path_fvg_only": {"smc_orb_path_mode": "fvg_only"},
        "path_mom_only": {"smc_orb_path_mode": "mom_only", "smc_orb_require_momentum": True, "smc_orb_momentum_mode": "one_bar"},
        "path_both": {"smc_orb_path_mode": "fvg_and_mom", "smc_orb_require_momentum": True, "smc_orb_momentum_mode": "one_bar"},
        "retest_close": {"smc_orb_fvg_retest_mode": "close"},
        "bias_off": {"smc_orb_bias_mode": "off"},
        "rsi_on": {"smc_orb_rsi_enabled": True},
        "rsi_on_slope": {"smc_orb_rsi_enabled": True, "smc_orb_rsi_slope": True},
        "rsi_tight": {"smc_orb_rsi_enabled": True, "smc_orb_rsi_call_min": 48, "smc_orb_rsi_call_max": 68,
                      "smc_orb_rsi_put_min": 32, "smc_orb_rsi_put_max": 52},
        "reject_body55": {"smc_orb_reject_body_min": 0.55},
        "reject_body60": {"smc_orb_reject_body_min": 0.60},
        "reject_body_only": {"smc_orb_reject_mode": "body"},
        "ema_sep_0.02": {"smc_orb_ema_sep_pct": 0.02},
        "hold_4": {"max_hold_bars": 4},
        "hold_8": {"max_hold_bars": 8},
        "hold_10": {"max_hold_bars": 10},
        "hold_12": {"max_hold_bars": 12},
        "stop_0.5": {"stop_atr_mult": 0.5},
        "stop_0.9": {"stop_atr_mult": 0.9},
        "stop_1.0": {"stop_atr_mult": 1.0},
        "tgt_0.8": {"target_atr_mult": 0.8},
        "tgt_1.2": {"target_atr_mult": 1.2},
        "tgt_1.5": {"target_atr_mult": 1.5},
        "trail_0.5": {"trailing_atr_mult": 0.5},
        "gap_5": {"smc_min_bars_between": 5},
        "gap_8": {"smc_min_bars_between": 8},
    }
    groups = {
        "vol": ["vol_1.05", "vol_1.10", "vol_1.25", "vol_1.35"],
        "or": ["or_min_30", "or_min_50", "or_min_60", "or_40_80", "or_45_90", "or_50_100"],
        "pad": ["pad_0.001", "pad_0.0015", "pad_0.003"],
        "brk_pad": ["brk_pad_0.001"],
        "fvg": ["fvg_0.012", "fvg_0.020"],
        "buf": ["buf_0.05", "buf_0.10"],
        "cut": ["cut_1030", "cut_1045", "cut_1130", "cut_1445"],
        "start": ["start_930"],
        "req": ["req_breakout", "req_fvg", "req_mom", "req_mom2"],
        "path": ["path_fvg_only", "path_mom_only", "path_both"],
        "retest": ["retest_close"],
        "bias": ["bias_off"],
        "rsi": ["rsi_on", "rsi_on_slope", "rsi_tight"],
        "reject": ["reject_body55", "reject_body60", "reject_body_only"],
        "ema": ["ema_sep_0.02"],
        "hold": ["hold_4", "hold_8", "hold_10", "hold_12"],
        "stop": ["stop_0.5", "stop_0.9", "stop_1.0"],
        "tgt": ["tgt_0.8", "tgt_1.2", "tgt_1.5"],
        "trail": ["trail_0.5"],
        "gap": ["gap_5", "gap_8"],
    }
    picked = {}
    for g, labels in groups.items():
        best_l = None
        best_s = base_score
        for lab in labels:
            row = by_label.get(lab)
            if not row or row["metrics"]["trades"] < MIN_TRADES:
                continue
            if row["score"] <= best_s:
                continue
            if row["metrics"]["win_rate"] + 0.5 < bm["win_rate"] and row["metrics"]["pnl"] < bm["pnl"]:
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
    from trading_shared.strategies.scalping_desk.constants import INSTRUMENTS

    lot = int(INSTRUMENTS[INSTRUMENT_KEY]["lot_size"])
    candles, source, from_date, to_date = get_candles()
    base = baseline()

    ranked = []
    print("=== Candidate scan ===", flush=True)
    for label, params in candidates(base):
        m = metrics(run_bt(candles, lot, params))
        sc = round(score_wr_pnl(m), 3)
        ranked.append({"label": label, "metrics": m, "score": sc, "params": params})
        print(
            f"  {label:18s} n={m['trades']:3d} WR={m['win_rate']:6.2f}% "
            f"PnL={m['pnl']:10.2f} PF={m['profit_factor']:5.2f} DD={m['max_dd']:10.2f} sc={sc:.2f}",
            flush=True,
        )
    ranked.sort(key=lambda r: r["score"], reverse=True)

    combined, applied = combine_winners(base, ranked)
    m_c = metrics(run_bt(candles, lot, combined))
    sc_c = round(score_wr_pnl(m_c), 3)
    print(f"\n=== Combined applied={json.dumps(applied, default=str)} ===", flush=True)
    print(f"  combined n={m_c['trades']} WR={m_c['win_rate']}% PnL={m_c['pnl']} PF={m_c['profit_factor']} sc={sc_c}", flush=True)
    ranked.append({"label": "combined", "metrics": m_c, "score": sc_c, "params": combined})

    baseline_row = next(r for r in ranked if r["label"] == "baseline")

    def acceptable(r):
        m = r["metrics"]
        if m["trades"] < MIN_TRADES:
            return False
        bm = baseline_row["metrics"]
        if m["win_rate"] >= bm["win_rate"] - 1.0 and m["pnl"] >= bm["pnl"] * 0.9:
            return True
        if m["win_rate"] >= bm["win_rate"] + 2.0 and m["pnl"] > bm["pnl"]:
            return True
        if m["pnl"] >= bm["pnl"] * 1.15 and m["win_rate"] >= bm["win_rate"] - 3.0:
            return True
        return r["label"] == "baseline"

    pool = [r for r in ranked if acceptable(r)] or [baseline_row]
    best = max(pool, key=lambda r: r["score"])
    print(f"\nSelected: {best['label']} score={best['score']}", flush=True)

    print("\n=== Walk-forward 60/20/20 ===", flush=True)
    wf = {}
    for name, params in (("baseline", baseline_row["params"]), ("best", best["params"])):
        parts = {}
        for part, a, b in (("train", 0.0, 0.6), ("validate", 0.6, 0.8), ("test", 0.8, 1.0)):
            m = metrics(run_bt(slice_frac(candles, a, b), lot, params))
            parts[part] = m
            print(f"  {name}/{part}: n={m['trades']} WR={m['win_rate']}% PnL={m['pnl']} PF={m['profit_factor']}", flush=True)
        wf[name] = parts

    def wf_ok(parts, baseline_parts):
        bv, bt = baseline_parts["validate"], baseline_parts["test"]
        v, t = parts["validate"], parts["test"]
        if v["trades"] + t["trades"] < max(4, MIN_TRADES // 2):
            return False
        if v["pnl"] + t["pnl"] < (bv["pnl"] + bt["pnl"]) - 8000:
            return False
        if v["win_rate"] + 10 < bv["win_rate"] and t["win_rate"] + 10 < bt["win_rate"]:
            return False
        return True

    final = best
    if best["label"] != "baseline" and not wf_ok(wf["best"], wf["baseline"]):
        print("Best failed walk-forward — scanning combos…", flush=True)
        fallback = baseline_row
        for r in ranked:
            if r["label"] not in ("combined",) and not r["label"].startswith("combo_"):
                continue
            if r["metrics"]["trades"] < MIN_TRADES:
                continue
            parts = {
                part: metrics(run_bt(slice_frac(candles, a, b), lot, r["params"]))
                for part, a, b in (("train", 0.0, 0.6), ("validate", 0.6, 0.8), ("test", 0.8, 1.0))
            }
            if wf_ok(parts, wf["baseline"]) and r["score"] > fallback["score"]:
                fallback = r
                wf["best"] = parts
        final = fallback
        print(f"Fallback selected: {final['label']}", flush=True)

    promote = final["label"] != "baseline" and (
        final["metrics"]["win_rate"] > baseline_row["metrics"]["win_rate"]
        or final["metrics"]["pnl"] > baseline_row["metrics"]["pnl"]
    )

    # Strip runtime-only keys for stored defaults
    promote_params = dict(final["params"])
    promote_params["smc_entry_scan_every"] = 2  # keep desk default scan spacing for offline; live forces 1
    promote_params["smc_max_bars"] = 15000

    report = {
        "strategy": STRATEGY_CODE,
        "source": source,
        "from_date": from_date,
        "to_date": to_date,
        "bars": len(candles),
        "baseline": {"metrics": baseline_row["metrics"], "score": baseline_row["score"], "params": baseline_row["params"]},
        "top": [{"label": r["label"], "metrics": r["metrics"], "score": r["score"]} for r in ranked[:15]],
        "combined_applied": applied,
        "combined_metrics": m_c,
        "selected": {
            "label": final["label"],
            "metrics": final["metrics"],
            "score": final["score"],
            "params": final["params"],
            "promote_params": promote_params,
            "promote": promote,
        },
        "walk_forward": wf,
    }
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"\nWrote {REPORT_PATH}", flush=True)
    print(
        f"PROMOTE={promote} label={final['label']} "
        f"WR {baseline_row['metrics']['win_rate']}->{final['metrics']['win_rate']} "
        f"PnL {baseline_row['metrics']['pnl']}->{final['metrics']['pnl']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
