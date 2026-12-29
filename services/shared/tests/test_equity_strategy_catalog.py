"""Tests for intraday/swing equity strategy catalog."""

from trading_shared.strategies.equity_strategy_catalog import (
    catalog_for_engine,
    confirmation_filter_for_code,
    resolve_strategy_code,
)


def test_intraday_catalog_has_modular_strategies():
    rows = catalog_for_engine("intraday")
    codes = [r["code"] for r in rows]
    assert codes == ["INTRA-ORB", "INTRA-VWAP-ORB"]
    assert len(rows) == 2
    assert all(r.get("live_default_enabled") is True for r in rows)


def test_swing_catalog_has_modular_strategies():
    rows = catalog_for_engine("swing")
    codes = [r["code"] for r in rows]
    assert codes == ["SWING-EMA", "SWING-RSI", "SWING-BO-ATR"]
    assert len(rows) == 3
    assert all(r.get("live_default_enabled") is True for r in rows)


def test_confirmation_filter_returns_strategy_id():
    assert confirmation_filter_for_code("INTRA-ORB") == "orb"
    assert confirmation_filter_for_code("INTRA-VWAP-ORB") == "vwap_orb"
    assert confirmation_filter_for_code("INTRA-ORB-VWAP-ADX") == "orb_vwap_adx"
    assert confirmation_filter_for_code("SWING-EMA") == "ema_trend"
    assert confirmation_filter_for_code("SWING-RSI") == "rsi_mean_reversion"
    assert confirmation_filter_for_code("SWING-BO-ATR") == "breakout_atr"


def test_resolve_unknown_code():
    assert resolve_strategy_code("BAD-CODE") is None
