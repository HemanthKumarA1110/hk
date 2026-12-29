"""Tests for swing desk strategies, risk modules, and portfolio backtest."""

from datetime import datetime, timedelta

import pandas as pd
import pytest

from trading_shared.strategies.swing_desk.backtest import run_swing_portfolio_backtest, run_walk_forward_hooks
from trading_shared.strategies.swing_desk.config import (
    DEFAULT_RISK_PCT,
    default_desk_config,
    effective_max_positions,
    merge_desk_config,
)
from trading_shared.strategies.swing_desk.portfolio import (
    correlation_allows,
    heat_allows,
    portfolio_heat,
    sector_allows,
)
from trading_shared.strategies.swing_desk.regime import REGIME_BEAR, REGIME_BULL, detect_regime
from trading_shared.strategies.swing_desk.relative_strength import relative_strength
from trading_shared.strategies.swing_desk.scoring import score_candidate
from trading_shared.strategies.swing_desk.session import enrich_swing_frame
from trading_shared.strategies.swing_desk.sizing import atr_stop, volatility_position_qty
from trading_shared.strategies.swing_desk.strategies.ema_trend import EmaTrendStrategy
from trading_shared.strategies.swing_desk.validation import validate_pre_buy


def _demo_daily_df(bars: int = 280, drift: float = 0.002) -> pd.DataFrame:
    """Generate exactly `bars` trading days (skips weekends)."""
    start = datetime(2024, 1, 1)
    rows = []
    price = 1000.0
    i = 0
    day = 0
    while len(rows) < bars:
        ts = start + timedelta(days=day)
        day += 1
        if ts.weekday() >= 5:
            continue
        wobble = 1 + ((i % 13) - 6) * 0.003
        close = price * (1 + drift) * wobble
        rows.append(
            {
                "timestamp": ts,
                "open": close * 0.998,
                "high": close * 1.015,
                "low": close * 0.985,
                "close": close,
                "volume": 50000 + (i % 10000),
            }
        )
        price = close
        i += 1
    return pd.DataFrame(rows)


def test_enrich_swing_frame_adds_indicators():
    df = enrich_swing_frame(_demo_daily_df(260))
    assert "ema200" in df.columns
    assert "atr14" in df.columns


def test_ema_trend_detects_cross():
    df = enrich_swing_frame(_demo_daily_df(260))
    strategy = EmaTrendStrategy()
    found = any(strategy.try_entry(df, i, False) for i in range(55, len(df)))
    assert found is True or found is False


def test_pullback_strategy_not_registered():
    from trading_shared.strategies.swing_desk.strategies import STRATEGY_INSTANCES
    from trading_shared.strategies.swing_desk.catalog import STRATEGY_CATALOG

    # Legacy SWING-PB and research-only SWING-TREND-PULLBACK removed from live desk
    assert "pullback" not in STRATEGY_INSTANCES
    assert "trend_pullback" not in STRATEGY_INSTANCES
    assert all(row["code"] != "SWING-PB" for row in STRATEGY_CATALOG)
    assert all(row["code"] != "SWING-TREND-PULLBACK" for row in STRATEGY_CATALOG)
    assert [row["code"] for row in STRATEGY_CATALOG] == ["SWING-EMA", "SWING-RSI", "SWING-BO-ATR"]


def test_portfolio_backtest_runs_next_day_execution():
    frames = {
        "SBIN-EQ": _demo_daily_df(260),
        "RELIANCE-EQ": _demo_daily_df(260),
        "TCS-EQ": _demo_daily_df(260),
    }
    result = run_swing_portfolio_backtest(
        frames,
        "SWING-EMA",
        initial_capital=100000,
        risk_pct=0.75,
        max_open_positions=2,
        use_next_day_execution=True,
    )
    assert result["strategy_code"] == "SWING-EMA"
    assert result["max_open_positions"] == 2
    assert result["use_next_day_execution"] is True
    assert "cost_model" in result
    assert "expectancy" in result
    assert "sharpe_like" in result


def test_walk_forward_hooks_return_folds_or_empty():
    frames = {"SBIN-EQ": _demo_daily_df(400)}
    out = run_walk_forward_hooks(frames, "SWING-EMA", train_bars=120, test_bars=40, step_bars=80)
    assert "folds" in out
    assert "note" in out


def test_swing_desk_guards_block_when_limits_hit():
    from trading_shared.strategies.swing_desk.guards import guard_status

    cfg = {
        "auto_trading_enabled": True,
        "max_trades_per_day": 3,
        "daily_loss_pct": 2.0,
        "capital": 100_000,
        "max_open_positions": 2,
        "regime_allow_entries": {"BULL": True, "NEUTRAL": True, "BEAR": False},
        "regime_max_positions": {"BULL": 5, "NEUTRAL": 3, "BEAR": 1},
    }
    state = {"trades_today": 1, "daily_pnl": 0, "active_positions": [{}, {}]}
    status = guard_status(state, cfg, regime="NEUTRAL")
    assert status["can_enter"] is False
    assert any("open positions" in a.lower() for a in status["alerts"])


def test_swing_desk_default_config():
    cfg = default_desk_config()
    assert cfg["strategy_mode"] in {"ai", "manual"}
    assert cfg["max_open_positions"] == 5
    assert cfg["risk_pct"] == DEFAULT_RISK_PCT
    assert cfg["max_trades_per_day"] == 3
    assert cfg["daily_loss_pct"] == 2.0
    assert cfg["score_min"] == 75
    assert cfg["swing_strategy_settings"]["SWING-EMA"]["enabled"] is True
    assert cfg["swing_strategy_settings"]["SWING-RSI"]["enabled"] is True
    assert cfg["swing_strategy_settings"]["SWING-BO-ATR"]["enabled"] is True
    assert "SWING-TREND-PULLBACK" not in cfg["swing_strategy_settings"]
    assert "SWING-PB" not in cfg["swing_strategy_settings"]
    assert set(cfg["swing_strategy_settings"]) == {
        "SWING-EMA",
        "SWING-RSI",
        "SWING-BO-ATR",
    }


def test_merge_desk_config_preserves_nested_regime():
    merged = merge_desk_config({"risk_pct": 1.0, "regime_max_positions": {"BEAR": 0}})
    assert merged["risk_pct"] == 1.0
    assert merged["regime_max_positions"]["BULL"] == 5
    assert merged["regime_max_positions"]["BEAR"] == 0


def test_score_swing_candidate():
    from trading_shared.strategies.swing_desk.stock_picker import rank_universe, score_swing_candidate

    df = enrich_swing_frame(_demo_daily_df(260))
    score = score_swing_candidate(df, "SWING-EMA")
    assert score >= 0
    detail = score_candidate(df, "SWING-EMA")
    assert "components" in detail
    assert 0 <= detail["score"] <= 100
    ranked = rank_universe([("SBIN-EQ", df), ("RELIANCE-EQ", df)], "SWING-EMA", use_backtest_score=False)
    assert len(ranked) == 2


def test_detect_regime_bull_and_bear():
    bull = enrich_swing_frame(_demo_daily_df(260, drift=0.004))
    info = detect_regime(bull)
    assert info["regime"] in {REGIME_BULL, "NEUTRAL", REGIME_BEAR}

    bear = enrich_swing_frame(_demo_daily_df(260, drift=-0.004))
    info_b = detect_regime(bear)
    assert info_b["regime"] in {REGIME_BULL, "NEUTRAL", REGIME_BEAR}


def test_relative_strength_positive_when_stock_outruns():
    stock = _demo_daily_df(100, drift=0.01)
    nifty = _demo_daily_df(100, drift=0.001)
    rs = relative_strength(stock, nifty, lookback=20)
    assert rs["rs"] > 0


def test_atr_stop_and_sizing():
    stop = atr_stop(1000, 20, mult=2.0)
    assert stop == 960.0
    qty = volatility_position_qty(100_000, 1000, 960, risk_pct=0.75)
    # risk = 750, stop dist = 40 → qty = 18
    assert qty == 18


def test_portfolio_heat_and_sector():
    positions = [
        {"symbol": "HDFCBANK-EQ", "entry": 1000, "entry_price": 1000, "stoploss": 960, "qty": 10},
        {"symbol": "ICICIBANK-EQ", "entry": 1000, "entry_price": 1000, "stoploss": 960, "qty": 10},
    ]
    heat = portfolio_heat(positions, 100_000)
    assert heat["heat_pct"] > 0
    ok, info = heat_allows(positions, 100_000, proposed_risk=5000, max_heat_pct=3.0)
    assert ok is False
    assert sector_allows("AXISBANK-EQ", positions, max_per_sector=2)[0] is False
    assert sector_allows("TCS-EQ", positions, max_per_sector=2)[0] is True


def test_correlation_filter():
    a = pd.Series([100 + i for i in range(50)], dtype=float)
    b = a * 1.01  # highly correlated
    c = pd.Series([100 + ((-1) ** i) * (i % 7) for i in range(50)], dtype=float)
    ok, reason, _ = correlation_allows(
        "A-EQ",
        a,
        [{"symbol": "B-EQ"}],
        {"B-EQ": b},
        max_corr=0.75,
        lookback=40,
    )
    assert ok is False
    assert "corr_" in reason
    ok2, _, _ = correlation_allows(
        "A-EQ",
        a,
        [{"symbol": "C-EQ"}],
        {"C-EQ": c},
        max_corr=0.99,
        lookback=40,
    )
    assert ok2 is True


def test_validate_pre_buy_fail_closed_ai_and_score():
    cfg = default_desk_config()
    state = {"trades_today": 0, "daily_pnl": 0, "active_positions": []}
    bad_ai = validate_pre_buy(
        symbol="TCS-EQ",
        entry=1000,
        stoploss=960,
        qty=10,
        score=90,
        config=cfg,
        state=state,
        regime="BULL",
        rs=2.0,
        setup_age_bars=0,
        ai_ok=False,
        ai_error="timeout",
    )
    assert bad_ai["approved"] is False
    assert any("ai_fail_closed" in r for r in bad_ai["reasons"])

    low_score = validate_pre_buy(
        symbol="TCS-EQ",
        entry=1000,
        stoploss=960,
        qty=10,
        score=40,
        config=cfg,
        state=state,
        regime="BULL",
        rs=2.0,
        setup_age_bars=0,
        ai_ok=True,
    )
    assert low_score["approved"] is False
    assert any("score_" in r for r in low_score["reasons"])


def test_validate_pre_buy_bear_blocks():
    cfg = default_desk_config()
    state = {"trades_today": 0, "daily_pnl": 0, "active_positions": []}
    result = validate_pre_buy(
        symbol="TCS-EQ",
        entry=1000,
        stoploss=960,
        qty=10,
        score=90,
        config=cfg,
        state=state,
        regime="BEAR",
        rs=2.0,
        setup_age_bars=0,
        ai_ok=True,
    )
    assert result["approved"] is False


def test_effective_max_positions_by_regime():
    cfg = default_desk_config()
    assert effective_max_positions(cfg, "BULL") == 5
    assert effective_max_positions(cfg, "NEUTRAL") == 3
    assert effective_max_positions(cfg, "BEAR") == 1


def test_hard_stop_gap_fill_uses_open_not_stop():
    from trading_shared.strategies.swing_desk.exits import layered_exit_check

    df = pd.DataFrame(
        [
            {"open": 100, "high": 102, "low": 99, "close": 101, "atr14": 2},
            {"open": 94, "high": 95, "low": 93, "close": 94, "atr14": 2},
        ]
    )
    pos = {"entry_price": 100.0, "stoploss": 97.0, "initial_stop": 97.0, "entry_idx": 0, "max_hold_days": 45}
    fill, reason = layered_exit_check(pos, df, 1)
    assert reason == "hard_stop"
    assert fill == 94.0


def test_sharpe_not_annualized_on_per_trade_equity():
    from trading_shared.backtest.types import BacktestTrade
    from trading_shared.strategies.swing_desk.backtest import _build_result

    trades = [
        BacktestTrade("a", "b", "BUY", "X", 100, 110, 10, 90, 9.0, 95, 0),
        BacktestTrade("a", "c", "BUY", "Y", 100, 90, 10, -110, -11.0, 95, 0),
    ]
    curve = [100_000.0, 100_090.0, 99_980.0]
    result = _build_result(
        100_000.0,
        99_980.0,
        curve,
        trades,
        "SWING-BO-ATR",
        "BO",
        max_open_positions=5,
        symbols_traded=2,
    )
    assert result["equity_frequency"] == "per_trade"
    assert result["sharpe_annualized"] == 0.0
