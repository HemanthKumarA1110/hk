"""Tests for intraday/swing equity strategy catalog."""

from trading_shared.strategies.equity_strategy_catalog import (
    catalog_for_engine,
    confirmation_filter_for_code,
    resolve_strategy_code,
)


def test_intraday_catalog_has_modular_strategies():
    rows = catalog_for_engine("intraday")
    codes = [r["code"] for r in rows]
    assert codes == ["INTRA-ORB", "INTRA-VWAP-ORB", "INTRA-ORB-VWAP-ADX"]
    assert len(rows) == 3


def test_swing_catalog_has_modular_strategies():
    rows = catalog_for_engine("swing")
    codes = [r["code"] for r in rows]
    assert codes == ["SWING-EMA", "SWING-RSI", "SWING-BO-ATR", "SWING-TREND-PULLBACK"]
    assert len(rows) == 4
    tp = next(r for r in rows if r["code"] == "SWING-TREND-PULLBACK")
    assert tp["live_default_enabled"] is False
    assert tp["id"] == "trend_pullback"


def test_confirmation_filter_returns_strategy_id():
    assert confirmation_filter_for_code("INTRA-ORB") == "orb"
    assert confirmation_filter_for_code("INTRA-VWAP-ORB") == "vwap_orb"
    assert confirmation_filter_for_code("INTRA-ORB-VWAP-ADX") == "orb_vwap_adx"
    assert confirmation_filter_for_code("SWING-EMA") == "ema_trend"
    assert confirmation_filter_for_code("SWING-RSI") == "rsi_mean_reversion"
    assert confirmation_filter_for_code("SWING-TREND-PULLBACK") == "trend_pullback"


def test_resolve_unknown_code():
    assert resolve_strategy_code("BAD-CODE") is None
