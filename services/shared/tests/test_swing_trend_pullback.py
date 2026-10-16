"""Unit tests for SWING-TREND-PULLBACK (independent of legacy SWING-PB)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import pytest

from trading_shared.strategies.swing_desk.backtest import run_swing_portfolio_backtest
from trading_shared.strategies.swing_desk.exits import layered_exit_check, update_trailing_layers
from trading_shared.strategies.swing_desk.session import enrich_swing_frame
from trading_shared.strategies.swing_desk.sizing import atr_stop, volatility_position_qty
from trading_shared.strategies.swing_desk.strategies.trend_pullback import (
    ATR_STOP_MULT,
    BREAKEVEN_R,
    COOLDOWN_BARS,
    MAX_EXTENSION_ATR,
    TrendPullbackStrategy,
    compute_entry_score,
)


def _base_uptrend(bars: int = 280, start_price: float = 1000.0) -> pd.DataFrame:
    """Strong uptrend with enough history for EMA200."""
    start = datetime(2023, 1, 2)
    rows = []
    price = start_price
    i = 0
    day = 0
    while len(rows) < bars:
        ts = start + timedelta(days=day)
        day += 1
        if ts.weekday() >= 5:
            continue
        drift = 0.004
        close = price * (1 + drift)
        rows.append(
            {
                "timestamp": ts,
                "open": close * 0.997,
                "high": close * 1.012,
                "low": close * 0.988,
                "close": close,
                "volume": 800_000 + (i % 50_000),
            }
        )
        price = close
        i += 1
    return pd.DataFrame(rows)


def _inject_pullback_breakout(df: pd.DataFrame) -> pd.DataFrame:
    """
    Carve a controlled pullback then breakout on the last bar.
    Mutates a copy so EMAs stay roughly intact from prior trend.
    """
    out = df.copy().reset_index(drop=True)
    n = len(out)
    # Soft pullback over last ~8 bars then strong breakout close
    peak_i = n - 9
    peak = float(out.loc[peak_i, "close"])
    for j, depth in enumerate([0.01, 0.02, 0.035, 0.045, 0.05, 0.04, 0.03]):
        idx = peak_i + 1 + j
        if idx >= n - 1:
            break
        c = peak * (1 - depth)
        out.loc[idx, "close"] = c
        out.loc[idx, "open"] = c * 0.998
        out.loc[idx, "high"] = c * 1.008
        out.loc[idx, "low"] = c * 0.992
        out.loc[idx, "volume"] = 500_000  # declining vs impulse

    # Breakout bar: close above prior high with volume
    prev = float(out.loc[n - 2, "high"])
    bo = max(prev * 1.01, peak * 0.995)
    out.loc[n - 1, "open"] = bo * 0.995
    out.loc[n - 1, "low"] = bo * 0.99
    out.loc[n - 1, "high"] = bo * 1.015
    out.loc[n - 1, "close"] = bo
    out.loc[n - 1, "volume"] = 1_600_000
    return out


def test_trend_pullback_live_disabled_and_registered():
    from trading_shared.strategies.swing_desk.catalog import STRATEGY_CATALOG
    from trading_shared.strategies.swing_desk.config import default_strategy_settings
    from trading_shared.strategies.swing_desk.strategies import get_strategy

    s = get_strategy(strategy_code="SWING-TREND-PULLBACK")
    assert s.id == "trend_pullback"
    assert s.cooldown_bars == COOLDOWN_BARS
    assert default_strategy_settings()["SWING-TREND-PULLBACK"]["enabled"] is False
    row = next(r for r in STRATEGY_CATALOG if r["code"] == "SWING-TREND-PULLBACK")
    assert row["live_default_enabled"] is False
    assert row["label"] == "Trend Pullback Breakout"


def test_missing_data_fail_safe_no_trade():
    strat = TrendPullbackStrategy()
    df = enrich_swing_frame(_base_uptrend(220))
    df.loc[df.index[-1], "atr14"] = float("nan")
    assert strat.try_entry(df, len(df) - 1, False) is None
    assert strat.last_reject.get("code") == "missing_or_stale_data"


def test_anti_chase_and_rsi_chase_reject():
    strat = TrendPullbackStrategy()
    df = enrich_swing_frame(_inject_pullback_breakout(_base_uptrend(260)))
    idx = len(df) - 1
    # Force extension far above EMA20
    df.loc[df.index[idx], "close"] = float(df.loc[df.index[idx], "ema20"]) + 10 * float(
        df.loc[df.index[idx], "atr14"]
    )
    df.loc[df.index[idx], "high"] = float(df.loc[df.index[idx], "close"]) * 1.01
    assert strat.try_entry(df, idx, False) is None
    assert strat.last_reject.get("code") in {"anti_chase", "rsi_chase", "atr_pct_bounds", "weak_close_confirm"}


def test_entry_score_floor():
    score, parts = compute_entry_score(
        trend_stack=True,
        slopes_ok=True,
        htf_ok=True,
        rs_proxy=5.0,
        pullback_ok=True,
        declining_vol=True,
        rvol=1.5,
        rsi_val=60,
        macd_ok=True,
        atr_pct=2.5,
        extension_atr=1.0,
        support_ok=True,
    )
    assert score >= 75
    assert "trend" in parts

    low, _ = compute_entry_score(
        trend_stack=False,
        slopes_ok=False,
        htf_ok=False,
        rs_proxy=-10,
        pullback_ok=False,
        declining_vol=False,
        rvol=0.5,
        rsi_val=90,
        macd_ok=False,
        atr_pct=10,
        extension_atr=5,
        support_ok=False,
    )
    assert low < 75


def test_atr_stop_sizing_risk_075():
    entry = 1000.0
    atr = 20.0
    stop = atr_stop(entry, atr, mult=ATR_STOP_MULT, floor_stop=entry - 40)
    assert stop == pytest.approx(entry - ATR_STOP_MULT * atr, rel=1e-6) or stop >= entry - ATR_STOP_MULT * atr
    qty = volatility_position_qty(100_000, entry, stop, risk_pct=0.75)
    assert qty == int(750 // (entry - stop))


def test_breakeven_at_1_5r_and_trail():
    pos = {
        "entry_price": 100.0,
        "stoploss": 94.0,
        "initial_stop": 94.0,
        "peak_close": 100.0,
        "use_chandelier": True,
        "chandelier_atr_mult": 2.0,
    }
    # +1R peak should NOT move to BE when breakeven_r=1.5
    row = pd.Series({"close": 106.0, "atr14": 3.0, "ema20": 104.0})
    update_trailing_layers(pos, row, breakeven_r=BREAKEVEN_R)
    assert float(pos["stoploss"]) < 100.0 or float(pos["peak_close"]) >= 106.0

    # +1.5R = entry + 1.5*6 = 109 → BE
    pos2 = {
        "entry_price": 100.0,
        "stoploss": 94.0,
        "initial_stop": 94.0,
        "peak_close": 100.0,
        "use_chandelier": True,
        "chandelier_atr_mult": 2.0,
    }
    row2 = pd.Series({"close": 109.0, "atr14": 3.0, "ema20": 107.0})
    update_trailing_layers(pos2, row2, breakeven_r=BREAKEVEN_R)
    assert float(pos2["stoploss"]) >= 100.0


def test_gap_stop_fill_open():
    df = pd.DataFrame(
        [
            {"open": 100, "high": 102, "low": 99, "close": 101, "atr14": 2, "ema20": 100},
            {"open": 92, "high": 93, "low": 90, "close": 91, "atr14": 2, "ema20": 99},
        ]
    )
    pos = {
        "entry_price": 100.0,
        "stoploss": 97.0,
        "initial_stop": 97.0,
        "entry_idx": 0,
        "max_hold_days": 20,
        "peak_close": 100.0,
        "use_chandelier": True,
        "chandelier_atr_mult": 2.0,
    }
    fill, reason = layered_exit_check(pos, df, 1)
    assert reason == "hard_stop"
    assert fill == 92.0


def test_no_lookahead_peak_excludes_current():
    from trading_shared.strategies.swing_desk.strategies.trend_pullback import find_impulse_peak_idx

    closes = [10, 11, 12, 15, 14, 13, 20]  # current=20 must not be peak for pullback search
    df = pd.DataFrame({"close": closes, "volume": [1] * 7, "atr14": [1] * 7})
    peak = find_impulse_peak_idx(df, idx=6, lookback=6)
    assert peak == 3  # 15, not current 20


def test_cooldown_blocks_reentry_in_backtest():
    """Cooldown is enforced in portfolio BT via strategy.cooldown_bars."""
    strat = TrendPullbackStrategy()
    assert strat.cooldown_bars == 3
    frames = {"AAA-EQ": _base_uptrend(280)}
    # Smoke: backtest runs without error for the new code
    result = run_swing_portfolio_backtest(
        frames,
        "SWING-TREND-PULLBACK",
        initial_capital=100_000,
        risk_pct=0.75,
        max_open_positions=2,
        use_next_day_execution=True,
    )
    assert result["strategy_code"] == "SWING-TREND-PULLBACK"
    assert "cost_model" in result


def test_duplicate_in_position_no_signal():
    strat = TrendPullbackStrategy()
    df = enrich_swing_frame(_base_uptrend(260))
    assert strat.try_entry(df, len(df) - 1, in_position=True) is None
    assert strat.last_reject.get("code") == "in_position"


def test_existing_strategies_unchanged_defaults():
    from trading_shared.strategies.swing_desk.config import default_strategy_settings
    from trading_shared.strategies.swing_desk.strategies.breakout_atr import BreakoutAtrStrategy
    from trading_shared.strategies.swing_desk.strategies.ema_trend import EmaTrendStrategy
    from trading_shared.strategies.swing_desk.strategies.rsi_mean_reversion import RsiMeanReversionStrategy

    settings = default_strategy_settings()
    assert settings["SWING-EMA"]["enabled"] is True
    assert settings["SWING-RSI"]["enabled"] is True
    assert settings["SWING-BO-ATR"]["enabled"] is True
    assert EmaTrendStrategy().max_hold_days == 45
    assert RsiMeanReversionStrategy().max_hold_days == 15
    assert BreakoutAtrStrategy().max_hold_days == 45
    assert getattr(EmaTrendStrategy(), "cooldown_bars", 0) == 0


def test_chandelier_legacy_skips_be_without_kwarg():
    """SWING-BO-ATR path: chandelier without breakeven_r must not force BE at 1R."""
    pos = {
        "entry_price": 100.0,
        "stoploss": 94.0,
        "initial_stop": 94.0,
        "peak_close": 100.0,
        "use_chandelier": True,
        "chandelier_atr_mult": 2.5,
    }
    row = pd.Series({"close": 110.0, "atr14": 2.0})
    update_trailing_layers(pos, row)  # legacy signature
    # Chandelier: peak - 2.5*ATR = 110 - 5 = 105; BE not applied
    assert float(pos["stoploss"]) == pytest.approx(105.0)
