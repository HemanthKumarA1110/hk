#!/usr/bin/env python3
"""Backtest + IS/OOS + sensitivity for SWING-TREND-PULLBACK.

Usage:
  USE_DEMO_DATA=1 python scripts/run_swing_trend_pullback_backtest.py
  BACKTEST_USER_ID=1 python scripts/run_swing_trend_pullback_backtest.py
"""

from __future__ import annotations

import json
import os
import sys
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

# Ensure shared package is importable when run from repo root
ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT / "services" / "shared"
if str(SHARED) not in sys.path:
    sys.path.insert(0, str(SHARED))


def _summarize(result: dict) -> dict:
    return {
        "trades": result.get("total_trades", 0),
        "win_rate": result.get("win_rate", 0),
        "total_pnl": result.get("total_pnl", 0),
        "max_drawdown": result.get("max_drawdown", 0),
        "profit_factor": result.get("profit_factor", 0),
        "expectancy": result.get("expectancy", 0),
        "sharpe_like": result.get("sharpe_like", 0),
        "sharpe_annualized": result.get("sharpe_annualized", 0),
        "cost_model": result.get("cost_model"),
        "use_next_day_execution": result.get("use_next_day_execution"),
        "symbols_traded": result.get("symbols_traded"),
        "data_source": result.get("data_source"),
        "evaluation_days": result.get("evaluation_days"),
    }


def main() -> int:
    from trading_shared.strategies.swing_desk.backtest import (
        run_swing_portfolio_backtest,
        run_swing_universe_backtest,
        run_walk_forward_hooks,
    )
    from trading_shared.strategies.swing_desk.session import enrich_swing_frame
    from trading_shared.strategies.swing_desk.strategies.trend_pullback import (
        ATR_STOP_MULT,
        MAX_PULLBACK_PCT,
        MIN_ENTRY_SCORE,
        RVOL_MIN,
        TrendPullbackStrategy,
    )

    code = "SWING-TREND-PULLBACK"
    user_id = int(os.environ.get("BACKTEST_USER_ID", "1"))
    days = int(os.environ.get("BACKTEST_DAYS", "365"))
    top_n = int(os.environ.get("BACKTEST_TOP_N", "20"))
    capital = float(os.environ.get("BACKTEST_CAPITAL", "100000"))
    max_pos = int(os.environ.get("BACKTEST_MAX_POSITIONS", "5"))
    use_demo = os.environ.get("USE_DEMO_DATA", "0").lower() in {"1", "true", "yes"}

    to_date = date.today()
    from_date = to_date - timedelta(days=days)
    report: dict = {
        "strategy_code": code,
        "live_default_enabled": False,
        "window": {"from": from_date.isoformat(), "to": to_date.isoformat()},
        "params": {
            "atr_stop_mult": ATR_STOP_MULT,
            "rvol_min": RVOL_MIN,
            "max_pullback_pct": MAX_PULLBACK_PCT,
            "min_entry_score": MIN_ENTRY_SCORE,
            "risk_pct": 0.75,
            "htf": "daily_ema200_slope_proxy_no_weekly_bars",
        },
        "baseline": None,
        "walk_forward": None,
        "sensitivity": [],
        "regime_note": "Regime gating is desk-level (BEAR blocks); strategy is long-only trend+pullback.",
        "honest_assessment": None,
    }

    print(f"SWING-TREND-PULLBACK backtest · {days}d eval · demo={use_demo}")

    frames: dict = {}
    baseline = None
    try:
        from trading_shared.db.session import SessionLocal
        from trading_shared.backtest.data_loader import BacktestDataLoader

        db = SessionLocal()
        loader = BacktestDataLoader(db)
        try:
            baseline = run_swing_universe_backtest(
                loader,
                user_id=user_id,
                strategy_code=code,
                exchange="NSE",
                interval="1d",
                from_date=from_date.isoformat(),
                to_date=to_date.isoformat(),
                use_demo_data=use_demo,
                initial_capital=capital,
                risk_pct=0.75,
                max_open_positions=max_pos,
                top_n=top_n,
                evaluation_days=days,
            )
            report["baseline"] = _summarize(baseline)
            # Recover frames from loader for WF if present on result
            frames = baseline.get("symbol_frames") or {}
        finally:
            db.close()
    except Exception as exc:
        print(f"Universe backtest failed ({exc}); falling back to synthetic demo frames")
        use_demo = True

    if not frames:
        # Synthetic multi-stock frames for smoke IS/OOS when Angel unavailable
        from datetime import datetime

        import pandas as pd

        def synth(seed: float, bars: int = 420) -> pd.DataFrame:
            rows = []
            price = seed
            i = 0
            day = 0
            start = datetime(2023, 6, 1)
            while len(rows) < bars:
                ts = start + timedelta(days=day)
                day += 1
                if ts.weekday() >= 5:
                    continue
                # Trend with occasional pullbacks
                phase = i % 40
                if 25 <= phase < 33:
                    drift = -0.006
                    vol = 400_000
                elif phase == 33:
                    drift = 0.012
                    vol = 1_500_000
                else:
                    drift = 0.0035
                    vol = 700_000 + (i % 40_000)
                close = price * (1 + drift)
                rows.append(
                    {
                        "timestamp": ts,
                        "open": close * 0.997,
                        "high": close * 1.015,
                        "low": close * 0.985,
                        "close": close,
                        "volume": vol,
                    }
                )
                price = close
                i += 1
            return pd.DataFrame(rows)

        frames = {
            "SBIN-EQ": synth(550),
            "RELIANCE-EQ": synth(2400),
            "TCS-EQ": synth(3200),
            "INFY-EQ": synth(1400),
            "HDFCBANK-EQ": synth(1600),
            "ICICIBANK-EQ": synth(900),
            "LT-EQ": synth(2800),
            "AXISBANK-EQ": synth(1000),
        }
        baseline = run_swing_portfolio_backtest(
            frames,
            code,
            initial_capital=capital,
            risk_pct=0.75,
            max_open_positions=max_pos,
            use_next_day_execution=True,
        )
        report["baseline"] = _summarize(baseline)
        report["baseline"]["data_source"] = "synthetic_demo"
        report["baseline"]["note"] = "Angel/DB unavailable — synthetic frames only; not a live edge claim."

    # Walk-forward
    try:
        wf = run_walk_forward_hooks(
            frames,
            code,
            train_bars=180,
            test_bars=60,
            step_bars=60,
            initial_capital=capital,
            risk_pct=0.75,
            max_open_positions=max_pos,
        )
        report["walk_forward"] = wf
    except Exception as exc:
        report["walk_forward"] = {"error": str(exc)}

    # Sensitivity (RVOL / pullback depth / stop mult) — temporary monkeypatch of module constants
    import trading_shared.strategies.swing_desk.strategies.trend_pullback as tp_mod

    sensitivities = [
        ("rvol_min", "RVOL_MIN", [1.0, 1.2, 1.5]),
        ("max_pullback_pct", "MAX_PULLBACK_PCT", [7.0, 10.0, 12.0]),
        ("atr_stop_mult", "ATR_STOP_MULT", [1.2, 1.5, 2.0]),
    ]
    for label, attr, values in sensitivities:
        original = getattr(tp_mod, attr)
        for val in values:
            setattr(tp_mod, attr, val)
            # Refresh singleton strategy constants used in try_entry via module globals
            try:
                res = run_swing_portfolio_backtest(
                    {k: v.copy() for k, v in frames.items()},
                    code,
                    initial_capital=capital,
                    risk_pct=0.75,
                    max_open_positions=max_pos,
                    use_next_day_execution=True,
                )
                report["sensitivity"].append(
                    {"param": label, "value": val, **_summarize(res)}
                )
            except Exception as exc:
                report["sensitivity"].append({"param": label, "value": val, "error": str(exc)})
        setattr(tp_mod, attr, original)

    # Honest assessment
    b = report["baseline"] or {}
    trades = int(b.get("trades") or 0)
    wr = float(b.get("win_rate") or 0)
    pnl = float(b.get("total_pnl") or 0)
    dd = float(b.get("max_drawdown") or 0)
    pf = float(b.get("profit_factor") or 0)
    folds = (report.get("walk_forward") or {}).get("folds") or []
    oos_positive = sum(1 for f in folds if float(f.get("oos_pnl") or 0) > 0)
    if trades < 15:
        verdict = (
            "INCONCLUSIVE — trade count too low for a robust edge claim. "
            "Keep live disabled; gather longer Angel history before enabling."
        )
    elif pnl <= 0 or pf < 1.1:
        verdict = (
            "NO ROBUST EDGE in this sample after costs. Do not enable live. "
            "Avoid curve-fitting; revisit only with multi-year OOS."
        )
    elif folds and oos_positive < max(1, len(folds) // 2):
        verdict = (
            "IS may look acceptable but OOS folds are weak. Treat as research-only; live stays disabled."
        )
    else:
        verdict = (
            "Tentative positive sample only — not a production go-live. "
            "Require multi-year Angel OOS + controlled DD before enabling."
        )
    report["honest_assessment"] = {
        "verdict": verdict,
        "trades": trades,
        "win_rate": wr,
        "pnl": pnl,
        "max_dd": dd,
        "profit_factor": pf,
        "oos_folds_positive": oos_positive,
        "oos_folds_total": len(folds),
        "live_enabled": False,
    }

    out_path = ROOT / "docs" / "SWING_TREND_PULLBACK_BT_RESULTS.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report["baseline"], indent=2, default=str))
    print("Assessment:", verdict)
    print("Wrote", out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
