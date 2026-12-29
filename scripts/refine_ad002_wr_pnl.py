#!/usr/bin/env python3
"""Refine SCALP-AD-002 (VWAP Bounce) for higher WR + PnL on 6m Angel One cache."""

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
REPORT_PATH = os.environ.get("REPORT_PATH", "/tmp/refine_ad002_wr_pnl_report.json")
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


def baseline() -> dict[str, Any]:
    from trading_shared.strategies.scalping_desk.vwap_bounce_tuning import VWAP_BOUNCE_NIFTY_DEFAULTS

    return dict(VWAP_BOUNCE_NIFTY_DEFAULTS)


def run_bt(candles, lot: int, vb: dict[str, Any]) -> dict[str, Any]:
    from trading_shared.strategies.scalping_desk.backtest import run_strategy_backtest

    return run_strategy_backtest(
        candles,
        "1m",
        lot,
        CAPITAL,
        strategy_code=STRATEGY_CODE,
        instrument_key=INSTRUMENT_KEY,
        params={"vwap_bounce": vb},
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
    return wr * 2.4 + min(pf, 2.8) * 22.0 + (pnl / 6000.0) - dd_pen * 8.0 + min(n, 80) * 0.12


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

    # VWAP proximity
    add("near_0.15", vb_near_pct=0.15, vb_near_atr_mult=0.0)
    add("near_0.18", vb_near_pct=0.18, vb_near_atr_mult=0.0)
    add("near_0.22", vb_near_pct=0.22, vb_near_atr_mult=0.0)
    add("near_0.25", vb_near_pct=0.25, vb_near_atr_mult=0.0)
    add("near_atr_0.20", vb_near_pct=0.0, vb_near_atr_mult=0.20)
    add("near_atr_0.30", vb_near_pct=0.0, vb_near_atr_mult=0.30)
    add("near_atr_0.35", vb_near_pct=0.0, vb_near_atr_mult=0.35)

    # Side mode
    add("side_cross", vb_side_mode="cross")
    add("side_prev", vb_side_mode="prev")
    add("side_disp_0.05", vb_side_mode="displace", vb_side_displace_atr=0.05)
    add("side_disp_0.10", vb_side_mode="displace", vb_side_displace_atr=0.10)

    # RSI bands
    add("call_prev_38", vb_call_prev_rsi_max=38)
    add("call_prev_40", vb_call_prev_rsi_max=40)
    add("call_prev_45", vb_call_prev_rsi_max=45)
    add("call_rsi_48_60", vb_call_rsi_min=48, vb_call_rsi_max=60)
    add("call_rsi_50_62", vb_call_rsi_min=50, vb_call_rsi_max=62)
    add("call_rsi_42_55", vb_call_rsi_min=42, vb_call_rsi_max=55)
    add("put_prev_52", vb_put_prev_rsi_min=52)
    add("put_prev_56", vb_put_prev_rsi_min=56)
    add("put_prev_58", vb_put_prev_rsi_min=58)
    add("put_rsi_40_52", vb_put_rsi_min=40, vb_put_rsi_max=52)
    add("put_rsi_45_58", vb_put_rsi_min=45, vb_put_rsi_max=58)
    add("rsi_turn_0.5", vb_rsi_turn_min=0.5)
    add("rsi_turn_1.0", vb_rsi_turn_min=1.0)
    add("rsi_turn_1.5", vb_rsi_turn_min=1.5)

    # Candle / close location
    add("candle_off", vb_candle_mode="off")
    add("candle_body40", vb_candle_mode="body40")
    add("candle_body50", vb_candle_mode="body50")
    add("close_loc_0.50", vb_close_loc_pct=0.50)
    add("close_loc_0.70", vb_close_loc_pct=0.70)
    add("close_loc_0", vb_close_loc_pct=0.0)
    add("multi_2", vb_multi_bar=2)

    # Risk / hold
    add("stop_0.70", vb_stop_atr_mult=0.70)
    add("stop_0.90", vb_stop_atr_mult=0.90)
    add("stop_1.00", vb_stop_atr_mult=1.00)
    add("stop_1.14", vb_stop_atr_mult=1.14)
    add("tgt_0.15", vb_target_atr_mult=0.15)
    add("tgt_0.20", vb_target_atr_mult=0.20)
    add("tgt_0.25", vb_target_atr_mult=0.25)
    add("tgt_0.30", vb_target_atr_mult=0.30)
    add("min_tgt_6", vb_min_target_pts=6.0)
    add("min_tgt_10", vb_min_target_pts=10.0)
    add("hold_6", vb_max_hold_bars=6)
    add("hold_8", vb_max_hold_bars=8)
    add("hold_10", vb_max_hold_bars=10)
    add("hold_15", vb_max_hold_bars=15)

    # Hand combos
    add(
        "combo_wr_a",
        vb_near_pct=0.18,
        vb_call_prev_rsi_max=40,
        vb_call_rsi_min=48,
        vb_call_rsi_max=60,
        vb_put_prev_rsi_min=56,
        vb_put_rsi_min=40,
        vb_put_rsi_max=52,
        vb_rsi_turn_min=0.5,
        vb_close_loc_pct=0.65,
        vb_candle_mode="body40",
        vb_stop_atr_mult=0.84,
        vb_target_atr_mult=0.15,
        vb_max_hold_bars=10,
    )
    add(
        "combo_wr_b",
        vb_near_pct=0.20,
        vb_side_mode="cross",
        vb_call_prev_rsi_max=40,
        vb_put_prev_rsi_min=56,
        vb_rsi_turn_min=1.0,
        vb_candle_mode="color",
        vb_close_loc_pct=0.60,
        vb_stop_atr_mult=0.90,
        vb_target_atr_mult=0.20,
        vb_max_hold_bars=8,
    )
    add(
        "combo_pnl_a",
        vb_near_pct=0.22,
        vb_call_rsi_min=48,
        vb_call_rsi_max=60,
        vb_put_rsi_min=42,
        vb_put_rsi_max=55,
        vb_rsi_turn_min=0.5,
        vb_close_loc_pct=0.55,
        vb_stop_atr_mult=0.84,
        vb_target_atr_mult=0.25,
        vb_max_hold_bars=12,
    )
    add(
        "combo_quality",
        vb_near_pct=0.18,
        vb_side_mode="prev",
        vb_call_prev_rsi_max=40,
        vb_call_rsi_min=48,
        vb_call_rsi_max=60,
        vb_put_prev_rsi_min=56,
        vb_put_rsi_min=40,
        vb_put_rsi_max=52,
        vb_rsi_turn_min=1.0,
        vb_candle_mode="body40",
        vb_close_loc_pct=0.65,
        vb_stop_atr_mult=0.90,
        vb_target_atr_mult=0.18,
        vb_max_hold_bars=8,
    )
    return rows


def combine_winners(base: dict[str, Any], ranked: list[dict[str, Any]]) -> tuple[dict[str, Any], dict]:
    base_score = next(r["score"] for r in ranked if r["label"] == "baseline")
    factor_map = {
        "near_0.15": {"vb_near_pct": 0.15, "vb_near_atr_mult": 0.0},
        "near_0.18": {"vb_near_pct": 0.18, "vb_near_atr_mult": 0.0},
        "near_0.22": {"vb_near_pct": 0.22, "vb_near_atr_mult": 0.0},
        "near_0.25": {"vb_near_pct": 0.25, "vb_near_atr_mult": 0.0},
        "near_atr_0.20": {"vb_near_pct": 0.0, "vb_near_atr_mult": 0.20},
        "near_atr_0.30": {"vb_near_pct": 0.0, "vb_near_atr_mult": 0.30},
        "near_atr_0.35": {"vb_near_pct": 0.0, "vb_near_atr_mult": 0.35},
        "side_cross": {"vb_side_mode": "cross"},
        "side_prev": {"vb_side_mode": "prev"},
        "side_disp_0.05": {"vb_side_mode": "displace", "vb_side_displace_atr": 0.05},
        "side_disp_0.10": {"vb_side_mode": "displace", "vb_side_displace_atr": 0.10},
        "call_prev_38": {"vb_call_prev_rsi_max": 38},
        "call_prev_40": {"vb_call_prev_rsi_max": 40},
        "call_prev_45": {"vb_call_prev_rsi_max": 45},
        "call_rsi_48_60": {"vb_call_rsi_min": 48, "vb_call_rsi_max": 60},
        "call_rsi_50_62": {"vb_call_rsi_min": 50, "vb_call_rsi_max": 62},
        "call_rsi_42_55": {"vb_call_rsi_min": 42, "vb_call_rsi_max": 55},
        "put_prev_52": {"vb_put_prev_rsi_min": 52},
        "put_prev_56": {"vb_put_prev_rsi_min": 56},
        "put_prev_58": {"vb_put_prev_rsi_min": 58},
        "put_rsi_40_52": {"vb_put_rsi_min": 40, "vb_put_rsi_max": 52},
        "put_rsi_45_58": {"vb_put_rsi_min": 45, "vb_put_rsi_max": 58},
        "rsi_turn_0.5": {"vb_rsi_turn_min": 0.5},
        "rsi_turn_1.0": {"vb_rsi_turn_min": 1.0},
        "rsi_turn_1.5": {"vb_rsi_turn_min": 1.5},
        "candle_off": {"vb_candle_mode": "off"},
        "candle_body40": {"vb_candle_mode": "body40"},
        "candle_body50": {"vb_candle_mode": "body50"},
        "close_loc_0.50": {"vb_close_loc_pct": 0.50},
        "close_loc_0.70": {"vb_close_loc_pct": 0.70},
        "close_loc_0": {"vb_close_loc_pct": 0.0},
        "multi_2": {"vb_multi_bar": 2},
        "stop_0.70": {"vb_stop_atr_mult": 0.70},
        "stop_0.90": {"vb_stop_atr_mult": 0.90},
        "stop_1.00": {"vb_stop_atr_mult": 1.00},
        "stop_1.14": {"vb_stop_atr_mult": 1.14},
        "tgt_0.15": {"vb_target_atr_mult": 0.15},
        "tgt_0.20": {"vb_target_atr_mult": 0.20},
        "tgt_0.25": {"vb_target_atr_mult": 0.25},
        "tgt_0.30": {"vb_target_atr_mult": 0.30},
        "min_tgt_6": {"vb_min_target_pts": 6.0},
        "min_tgt_10": {"vb_min_target_pts": 10.0},
        "hold_6": {"vb_max_hold_bars": 6},
        "hold_8": {"vb_max_hold_bars": 8},
        "hold_10": {"vb_max_hold_bars": 10},
        "hold_15": {"vb_max_hold_bars": 15},
    }
    groups = {
        "near": ["near_0.15", "near_0.18", "near_0.22", "near_0.25", "near_atr_0.20", "near_atr_0.30", "near_atr_0.35"],
        "side": ["side_cross", "side_prev", "side_disp_0.05", "side_disp_0.10"],
        "call_prev": ["call_prev_38", "call_prev_40", "call_prev_45"],
        "call_rsi": ["call_rsi_48_60", "call_rsi_50_62", "call_rsi_42_55"],
        "put_prev": ["put_prev_52", "put_prev_56", "put_prev_58"],
        "put_rsi": ["put_rsi_40_52", "put_rsi_45_58"],
        "turn": ["rsi_turn_0.5", "rsi_turn_1.0", "rsi_turn_1.5"],
        "candle": ["candle_off", "candle_body40", "candle_body50"],
        "close_loc": ["close_loc_0.50", "close_loc_0.70", "close_loc_0"],
        "multi": ["multi_2"],
        "stop": ["stop_0.70", "stop_0.90", "stop_1.00", "stop_1.14"],
        "tgt": ["tgt_0.15", "tgt_0.20", "tgt_0.25", "tgt_0.30"],
        "min_tgt": ["min_tgt_6", "min_tgt_10"],
        "hold": ["hold_6", "hold_8", "hold_10", "hold_15"],
    }
    by_label = {r["label"]: r for r in ranked}
    bm = by_label["baseline"]["metrics"]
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
    _patch()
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
        if m["win_rate"] >= bm["win_rate"] + 2.0 and m["pnl"] > 0:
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
        if v["trades"] + t["trades"] < max(6, MIN_TRADES // 2):
            return False
        if v["pnl"] + t["pnl"] < (bv["pnl"] + bt["pnl"]) - 5000:
            return False
        if v["win_rate"] + 8 < bv["win_rate"] and t["win_rate"] + 8 < bt["win_rate"]:
            return False
        return True

    final = best
    if best["label"] != "baseline" and not wf_ok(wf["best"], wf["baseline"]):
        print("Best failed walk-forward — scanning combos/top…", flush=True)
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
