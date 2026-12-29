#!/usr/bin/env python3
"""OFAT refine for live swing strategies (SWING-EMA / RSI / BO-ATR).

Loads Angel One daily Nifty-50 once, caches frames, then one-factor-at-a-time
sweeps class tunables. Promotes only when WR + PnL score beats baseline with
enough trades.

Usage (EC2 strategy-engine / backtesting container):
  BACKTEST_USER_ID=1 python /tmp/refine_swing_wr_pnl.py
"""

from __future__ import annotations

import json
import os
import pickle
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from trading_shared.backtest.data_loader import BacktestDataLoader
from trading_shared.db.session import SessionLocal
from trading_shared.strategies.swing_desk.backtest import run_swing_portfolio_backtest
from trading_shared.strategies.swing_desk.session import WARMUP_BARS, WARMUP_CALENDAR_DAYS
from trading_shared.strategies.swing_desk.stock_picker import default_universe, rank_universe
from trading_shared.strategies.swing_desk.strategies import STRATEGY_INSTANCES
from trading_shared.strategies.swing_desk.strategies import breakout_atr as bo_mod
from trading_shared.strategies.swing_desk.strategies import ema_trend as ema_mod
from trading_shared.strategies.swing_desk.strategies import rsi_mean_reversion as rsi_mod

CACHE = Path(os.environ.get("SWING_CACHE", "/tmp/swing_refine_frames.pkl"))
REPORT = Path(os.environ.get("SWING_REPORT", "/tmp/refine_swing_wr_pnl_report.json"))
EVAL_DAYS = int(os.environ.get("BACKTEST_DAYS", "365"))
TOP_N = int(os.environ.get("BACKTEST_TOP_N", "20"))
CAPITAL = float(os.environ.get("BACKTEST_CAPITAL", "100000"))
RISK = float(os.environ.get("BACKTEST_RISK_PCT", "0.75"))
MAX_POS = int(os.environ.get("BACKTEST_MAX_POSITIONS", "5"))
MIN_TRADES = int(os.environ.get("MIN_TRADES", "5"))
USER_ID = int(os.environ.get("BACKTEST_USER_ID", "1"))


def _score(m: dict) -> float:
    """Blend win-rate and expectancy; light PF bonus; mild DD penalty."""
    wr = float(m.get("win_rate") or 0)
    exp = float(m.get("expectancy") or 0)
    pf = float(m.get("profit_factor") or 0)
    dd = float(m.get("max_drawdown") or 0)
    pnl = float(m.get("total_pnl") or 0)
    n = int(m.get("total_trades") or 0)
    if n < MIN_TRADES:
        return -1e9
    return wr * 1.2 + min(exp, 2500) / 40 + min(pf, 3) * 8 + min(pnl, 80000) / 4000 - dd * 0.35


def _metrics(result: dict) -> dict:
    return {
        "total_trades": int(result.get("total_trades") or 0),
        "win_rate": float(result.get("win_rate") or 0),
        "total_pnl": float(result.get("total_pnl") or 0),
        "profit_factor": float(result.get("profit_factor") or 0),
        "expectancy": float(result.get("expectancy") or 0),
        "max_drawdown": float(result.get("max_drawdown") or 0),
    }


def _apply(strategy_id: str, overrides: dict[str, Any]) -> dict[str, Any]:
    """Apply overrides to singleton instance; return previous values for restore."""
    strat = STRATEGY_INSTANCES[strategy_id]
    prev: dict[str, Any] = {}
    for k, v in overrides.items():
        prev[k] = getattr(strat, k)
        setattr(strat, k, v)
    return prev


def _restore(strategy_id: str, prev: dict[str, Any]) -> None:
    strat = STRATEGY_INSTANCES[strategy_id]
    for k, v in prev.items():
        setattr(strat, k, v)


def _filter_eval(result: dict, eval_days: int, end: date) -> dict:
    if not eval_days:
        return result
    from trading_shared.strategies.swing_desk.backtest import _recompute_from_trades, _trades_in_window

    eval_start = end - timedelta(days=eval_days)
    filtered = _trades_in_window(result["trades"], eval_start, end)
    if not filtered:
        out = deepcopy(result)
        out["total_trades"] = 0
        out["win_rate"] = 0.0
        out["total_pnl"] = 0.0
        out["profit_factor"] = 0.0
        out["expectancy"] = 0.0
        return out
    return _recompute_from_trades(
        result,
        filtered,
        CAPITAL,
        result.get("strategy_code"),
        result.get("strategy_label", result.get("strategy_code")),
        MAX_POS,
        result.get("symbols_traded") or len(result.get("picked_stocks") or []),
    )


def load_frames() -> tuple[dict[str, pd.DataFrame], date, str]:
    if CACHE.exists() and os.environ.get("SWING_RELOAD", "0") not in {"1", "true"}:
        payload = pickle.loads(CACHE.read_bytes())
        print(f"cache hit {CACHE} symbols={len(payload['frames'])}", flush=True)
        return payload["frames"], payload["end"], payload["source"]

    to_date = date.today()
    load_from = to_date - timedelta(days=WARMUP_CALENDAR_DAYS + EVAL_DAYS)
    db = SessionLocal()
    loader = BacktestDataLoader(db)
    frames: dict[str, pd.DataFrame] = {}
    source = "unknown"
    try:
        for symbol in default_universe():
            try:
                token, resolved = loader.resolve_token(symbol, None)
                df, src = loader.load(
                    user_id=USER_ID,
                    symbol=resolved,
                    token=token,
                    exchange="NSE",
                    interval="1d",
                    from_date=load_from.isoformat(),
                    to_date=to_date.isoformat(),
                    use_demo_data=False,
                )
                if len(df) >= WARMUP_BARS:
                    frames[resolved] = df
                    source = src
            except Exception as exc:
                print(f"skip {symbol}: {exc}", flush=True)
    finally:
        db.close()
    if not frames:
        raise SystemExit("No Angel One daily frames loaded")
    CACHE.write_bytes(pickle.dumps({"frames": frames, "end": to_date, "source": source}))
    print(f"cached {len(frames)} symbols → {CACHE} source={source}", flush=True)
    return frames, to_date, source


def pick_frames(all_frames: dict[str, pd.DataFrame], strategy_code: str) -> dict[str, pd.DataFrame]:
    # Param OFAT needs breadth; live ranking is separate. Optionally trim to TOP_N by bar count.
    if os.environ.get("SWING_USE_RANK", "0").lower() in {"1", "true", "yes"}:
        frame_list = list(all_frames.items())
        ranked = rank_universe(frame_list, strategy_code) if len(frame_list) > 1 else []
        if ranked and TOP_N:
            pick = {row["symbol"] for row in ranked[:TOP_N]}
            return {s: df for s, df in all_frames.items() if s in pick}
        return all_frames
    # Prefer deepest histories first
    ordered = sorted(all_frames.items(), key=lambda kv: len(kv[1]), reverse=True)
    if TOP_N and TOP_N > 0:
        ordered = ordered[:TOP_N]
    return dict(ordered)


def run_one(frames: dict[str, pd.DataFrame], code: str, end: date) -> dict:
    result = run_swing_portfolio_backtest(
        frames,
        code,
        initial_capital=CAPITAL,
        risk_pct=RISK,
        max_open_positions=MAX_POS,
        use_next_day_execution=True,
    )
    result["symbols_traded"] = len(frames)
    return _filter_eval(result, EVAL_DAYS, end)


# Candidate grids (baseline first). Values map to instance attributes.
GRIDS: dict[str, list[tuple[str, dict[str, Any]]]] = {
    "SWING-EMA": [
        ("baseline", {}),
        ("sep_0.10", {"min_ema_sep_pct": 0.10}),
        ("sep_0.20", {"min_ema_sep_pct": 0.20}),
        ("sep_0.25", {"min_ema_sep_pct": 0.25}),
        ("vol_1.15", {"vol_mult": 1.15}),
        ("vol_1.25", {"vol_mult": 1.25}),
        ("ext_2.0", {"max_extension_atr": 2.0}),
        ("ext_3.0", {"max_extension_atr": 3.0}),
        ("trail_4.5", {"trail_pct": 4.5}),
        ("trail_6.5", {"trail_pct": 6.5}),
        ("atr_1.75", {"atr_stop_mult": 1.75}),
        ("atr_2.25", {"atr_stop_mult": 2.25}),
        ("target_2.0", {"target_r": 2.0}),
        ("target_3.0", {"target_r": 3.0}),
        ("hold_30", {"max_hold_days": 30}),
        ("combo_tight", {"min_ema_sep_pct": 0.20, "vol_mult": 1.15, "max_extension_atr": 2.0, "target_r": 2.5}),
        ("combo_wr", {"min_ema_sep_pct": 0.25, "vol_mult": 1.25, "trail_pct": 4.5, "atr_stop_mult": 1.75, "target_r": 2.0}),
    ],
    "SWING-RSI": [
        ("baseline", {}),
        ("entry_30", {"rsi_entry": 30}),
        ("entry_32", {"rsi_entry": 32}),
        ("entry_38", {"rsi_entry": 38}),
        ("entry_40", {"rsi_entry": 40}),
        ("exit_55", {"rsi_exit": 55}),
        ("exit_62", {"rsi_exit": 62}),
        ("exit_65", {"rsi_exit": 65}),
        ("vol_1.1", {"vol_mult": 1.1}),
        ("vol_1.2", {"vol_mult": 1.2}),
        ("atr_1.75", {"atr_stop_mult": 1.75}),
        ("atr_2.25", {"atr_stop_mult": 2.25}),
        ("target_2.0", {"target_r": 2.0}),
        ("target_2.5", {"target_r": 2.5}),
        ("hold_10", {"max_hold_days": 10}),
        ("hold_20", {"max_hold_days": 20}),
        ("combo_wr", {"rsi_entry": 32, "rsi_exit": 62, "vol_mult": 1.1, "target_r": 2.5, "atr_stop_mult": 1.75}),
        ("combo_pnl", {"rsi_entry": 38, "rsi_exit": 65, "vol_mult": 1.0, "target_r": 2.5, "max_hold_days": 20}),
    ],
    "SWING-BO-ATR": [
        ("baseline", {}),
        ("vol_1.15", {"vol_mult": 1.15}),
        ("vol_1.35", {"vol_mult": 1.35}),
        ("vol_1.50", {"vol_mult": 1.50}),
        ("buf_0.05", {"breakout_buffer_pct": 0.05}),
        ("buf_0.20", {"breakout_buffer_pct": 0.20}),
        ("chase_1.0", {"max_chase_atr": 1.0}),
        ("chase_2.0", {"max_chase_atr": 2.0}),
        ("chand_2.0", {"chandelier_mult": 2.0}),
        ("chand_3.0", {"chandelier_mult": 3.0}),
        ("atr_1.75", {"atr_stop_mult": 1.75}),
        ("atr_2.25", {"atr_stop_mult": 2.25}),
        ("target_2.0", {"target_r": 2.0}),
        ("target_3.0", {"target_r": 3.0}),
        ("hold_30", {"max_hold_days": 30}),
        ("combo_wr", {"vol_mult": 1.35, "max_chase_atr": 1.0, "breakout_buffer_pct": 0.15, "target_r": 2.0}),
        ("combo_pnl", {"vol_mult": 1.15, "max_chase_atr": 2.0, "chandelier_mult": 3.0, "target_r": 3.0, "atr_stop_mult": 2.25}),
    ],
}

CODE_TO_ID = {
    "SWING-EMA": "ema_trend",
    "SWING-RSI": "rsi_mean_reversion",
    "SWING-BO-ATR": "breakout_atr",
}

# Map attribute → module constant name for promote patch hints
PROMOTE_CONST = {
    "ema_trend": {
        "min_ema_sep_pct": ("MIN_EMA_SEP_PCT", ema_mod),
        "vol_mult": ("VOL_MULT", ema_mod),
        "trail_pct": ("TRAIL_PCT", ema_mod),
        "atr_stop_mult": ("ATR_STOP_MULT", ema_mod),
        "max_extension_atr": ("MAX_EXTENSION_ATR", ema_mod),
        "target_r": ("TARGET_R", ema_mod),
        "max_hold_days": None,
    },
    "rsi_mean_reversion": {
        "rsi_entry": ("RSI_ENTRY", rsi_mod),
        "rsi_exit": ("RSI_EXIT", rsi_mod),
        "atr_stop_mult": ("ATR_STOP_MULT", rsi_mod),
        "vol_mult": ("VOL_MULT", rsi_mod),
        "target_r": ("TARGET_R", rsi_mod),
        "max_hold_days": ("MAX_HOLD_DAYS", rsi_mod),
    },
    "breakout_atr": {
        "vol_mult": ("VOL_MULT", bo_mod),
        "breakout_buffer_pct": ("BREAKOUT_BUFFER_PCT", bo_mod),
        "chandelier_mult": ("CHANDELIER_MULT", bo_mod),
        "atr_stop_mult": ("ATR_STOP_MULT", bo_mod),
        "max_chase_atr": ("MAX_CHASE_ATR", bo_mod),
        "target_r": ("TARGET_R", bo_mod),
        "max_hold_days": None,
    },
}


def refine_code(all_frames: dict[str, pd.DataFrame], code: str, end: date) -> dict:
    sid = CODE_TO_ID[code]
    frames = pick_frames(all_frames, code)
    print(f"\n=== {code} · {len(frames)} symbols · eval {EVAL_DAYS}d ===", flush=True)
    rows = []
    baseline_m = None
    for label, overrides in GRIDS[code]:
        prev = _apply(sid, overrides)
        try:
            res = run_one(frames, code, end)
            m = _metrics(res)
            sc = _score(m)
            rows.append({"label": label, "overrides": overrides, "metrics": m, "score": sc})
            print(
                f"  {label:14} n={m['total_trades']:3} wr={m['win_rate']:5.1f}% "
                f"pnl={m['total_pnl']:9.0f} pf={m['profit_factor']:.2f} dd={m['max_drawdown']:.1f} score={sc:.1f}",
                flush=True,
            )
            if label == "baseline":
                baseline_m = m
        finally:
            _restore(sid, prev)

    rows.sort(key=lambda r: r["score"], reverse=True)
    best = rows[0]
    base_score = next(r["score"] for r in rows if r["label"] == "baseline")
    promote = (
        best["label"] != "baseline"
        and best["score"] > base_score + 2.0
        and best["metrics"]["total_pnl"] >= (baseline_m or {}).get("total_pnl", 0)
        and best["metrics"]["win_rate"] >= (baseline_m or {}).get("win_rate", 0) - 1.0
    )
    # Prefer also improving WR when PnL similar
    if not promote:
        for r in rows:
            if r["label"] == "baseline":
                continue
            bm = baseline_m or {}
            if (
                r["metrics"]["win_rate"] >= bm.get("win_rate", 0) + 2
                and r["metrics"]["total_pnl"] >= bm.get("total_pnl", 0) * 0.9
                and r["score"] > base_score
            ):
                best = r
                promote = True
                break

    return {
        "strategy": code,
        "symbols": len(frames),
        "baseline": next(r for r in rows if r["label"] == "baseline"),
        "top": rows[:8],
        "selected": best,
        "promote": promote,
    }


def main() -> int:
    print(f"Swing refine start {datetime.utcnow().isoformat()}Z", flush=True)
    frames, end, source = load_frames()
    report = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "source": source,
        "eval_days": EVAL_DAYS,
        "top_n": TOP_N,
        "capital": CAPITAL,
        "strategies": {},
    }
    for code in ("SWING-EMA", "SWING-RSI", "SWING-BO-ATR"):
        report["strategies"][code] = refine_code(frames, code, end)

    REPORT.write_text(json.dumps(report, indent=2, default=str))
    print(f"\nWrote {REPORT}", flush=True)
    for code, block in report["strategies"].items():
        sel = block["selected"]
        print(
            f"  {code}: promote={block['promote']} → {sel['label']} "
            f"wr={sel['metrics']['win_rate']}% pnl={sel['metrics']['total_pnl']:.0f}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
