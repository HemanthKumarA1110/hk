"""Unit tests for INTRA-ORB / INTRA-VWAP-ORB configurable entry/exit/risk rules."""

from __future__ import annotations

from datetime import datetime, timedelta, time

import pandas as pd

from trading_shared.strategies.intraday_desk.intra_orb_tuning import merge_intra_orb_params, normalize_stop_mode
from trading_shared.strategies.intraday_desk.intra_vwap_orb_tuning import merge_intra_vwap_orb_params
from trading_shared.strategies.intraday_desk.session import enrich_intraday_frame, position_qty
from trading_shared.strategies.intraday_desk.strategies.orb import OpeningRangeBreakout
from trading_shared.strategies.intraday_desk.strategies.vwap_orb_trend import VwapOrbTrendFilter
from trading_shared.strategies.intraday_desk.variations import orb_variations, vwap_orb_variations


def _orb_breakout_frame() -> pd.DataFrame:
    """Synthetic day with a clear post-OR long breakout candle."""
    warm = []
    tw = datetime(2025, 1, 3, 9, 15)
    price = 99.0
    for _ in range(40):
        warm.append(
            {
                "timestamp": tw,
                "open": price,
                "high": price + 0.3,
                "low": price - 0.3,
                "close": price + 0.1,
                "volume": 10000,
            }
        )
        price += 0.05
        tw += timedelta(minutes=5)

    rows = []
    t = datetime(2025, 1, 6, 9, 15)
    for i in range(20):
        if i < 8:
            rows.append(
                {
                    "timestamp": t,
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.8,
                    "close": 100.5,
                    "volume": 8000,
                }
            )
        elif i == 8:
            rows.append(
                {
                    "timestamp": t,
                    "open": 100.4,
                    "high": 100.9,
                    "low": 100.1,
                    "close": 100.6,
                    "volume": 9000,
                }
            )
        elif i == 9:
            rows.append(
                {
                    "timestamp": t,
                    "open": 100.7,
                    "high": 102.5,
                    "low": 100.6,
                    "close": 102.2,
                    "volume": 50000,
                }
            )
        else:
            px = 102.0 + (i - 9) * 0.1
            rows.append(
                {
                    "timestamp": t,
                    "open": px - 0.05,
                    "high": px + 0.2,
                    "low": px - 0.2,
                    "close": px,
                    "volume": 15000,
                }
            )
        t += timedelta(minutes=5)
    return pd.DataFrame(warm + rows)


def test_normalize_stop_mode_aliases():
    assert normalize_stop_mode("FIXED_PERCENT") == "FIXED_PERCENT"
    assert normalize_stop_mode("pct") == "FIXED_PERCENT"
    assert normalize_stop_mode("ATR") == "ATR"
    assert normalize_stop_mode(None, "or_low") == "OR_STRUCTURE"
    assert normalize_stop_mode(None, "or_mid") == "OR_MID"


def test_orb_defaults_preserve_fixed_percent_stop():
    p = merge_intra_orb_params(None)
    assert p["stop_mode"] == "FIXED_PERCENT"
    assert p["stop_method"] == "pct"
    assert float(p["stop_pct"]) == 0.20
    assert int(p["max_trades_per_day"]) == 1
    assert int(p["ema_period"]) == 34


def test_orb_entry_end_alias_latest_entry_time():
    p = merge_intra_orb_params({"latest_entry_time_min": 13 * 60 + 30})
    assert p["entry_end_min"] == 13 * 60 + 30
    p2 = merge_intra_orb_params({"entry_end_min": 14 * 60})
    assert p2["latest_entry_time_min"] == 14 * 60


def test_orb_confirmed_breakout_and_reject_reason():
    p = merge_intra_orb_params(
        {
            "or_end_min": 9 * 60 + 55,
            "entry_start_min": 9 * 60 + 55,
            "entry_end_min": 11 * 60,
            "breakout_buffer_pct": 0.15,
            "vol_mult": 0.5,
            "candle_body_min": 0.0,
            "min_or_width_pct": 0.05,
            "max_or_width_pct": 5.0,
            "require_price_above_ema34": False,
            "first_breakout_mode": "prev_not_above",
            "enable_reject_logging": True,
        }
    )
    df = enrich_intraday_frame(
        _orb_breakout_frame(),
        or_end=time(9, 55),
        ema_periods=[9, 21, 34],
        vol_lookback=10,
        ema_trend_period=34,
        atr_period=14,
    )
    strat = OpeningRangeBreakout(p)
    signal = None
    hit_idx = None
    for i in range(25, len(df)):
        signal = strat.try_entry(df, i, traded_today=False)
        if signal:
            hit_idx = i
            break
    assert signal is not None
    assert signal.side == "BUY"
    assert signal.context is not None
    assert "or_high" in signal.context
    assert strat.try_entry(df, hit_idx, traded_today=True) is None
    assert strat.last_reject_reason == "MAX_TRADES_REACHED"


def test_orb_stop_modes():
    strat = OpeningRangeBreakout({"stop_mode": "FIXED_PERCENT", "stop_pct": 0.20})
    assert strat._compute_stop(close=100.0, or_high=101.0, or_low=99.0, atr=1.0) == 99.8

    strat_atr = OpeningRangeBreakout({"stop_mode": "ATR", "stop_atr_mult": 1.5})
    assert strat_atr._compute_stop(close=100.0, or_high=101.0, or_low=99.0, atr=2.0) == 97.0

    strat_or = OpeningRangeBreakout({"stop_mode": "OR_STRUCTURE"})
    assert strat_or._compute_stop(close=100.0, or_high=101.0, or_low=98.5, atr=1.0) == 98.5


def test_position_qty_never_exceeds_capital():
    qty = position_qty(equity=10_000, entry=100.0, stoploss=99.9, risk_pct=1.0)
    assert qty <= 100
    assert qty == min(int((10000 * 0.01) // 0.1), 100)
    assert position_qty(equity=50, entry=100.0, stoploss=99.0, risk_pct=1.0) == 0


def test_vwap_defaults_backward_compatible():
    p = merge_intra_vwap_orb_params(None)
    assert p["breakout_buffer_pct"] == 0.0
    assert p["partial_exit_enabled"] is True
    assert p["trail_ema_period"] == 5
    assert p["enable_volatility_filter"] is False
    assert p["require_vwap_filter"] is True


def test_vwap_breakeven_r_trigger():
    s = VwapOrbTrendFilter(
        {
            "enable_breakeven": True,
            "breakeven_trigger_r": 1.0,
            "breakeven_buffer_pct": 0.0,
            "partial_exit_enabled": False,
            "trail_activation_r": 99.0,
            "trail_ema_period": 5,
        }
    )
    rows = []
    t = datetime(2025, 1, 6, 10, 0)
    for i in range(30):
        close = 110.0 + i * 0.5
        rows.append(
            {
                "timestamp": t,
                "open": close - 0.1,
                "high": close + 0.3,
                "low": close - 0.3,
                "close": close,
                "volume": 20000,
                "atr": 1.0,
                "ema5": close - 2.0,
            }
        )
        t += timedelta(minutes=5)
    df = pd.DataFrame(rows)
    pos = {
        "side": "BUY",
        "entry_price": 110.0,
        "stoploss": 108.0,
        "initial_stoploss": 108.0,
        "highest_price": 110.0,
        "scaled_out": False,
        "breakeven_moved": False,
    }
    s.try_exit(pos, df, 5)
    assert pos["breakeven_moved"] is True
    assert float(pos["stoploss"]) >= 110.0


def test_vwap_vol_filter_rejects_narrow_or():
    s = VwapOrbTrendFilter(
        {
            "enable_volatility_filter": True,
            "min_or_width_pct": 2.0,
            "max_or_width_pct": 5.0,
            "min_atr_pct": 0.0,
            "vol_mult": 0.1,
            "or_end_min": 9 * 60 + 30,
            "entry_start_min": 9 * 60 + 30,
            "entry_end_min": 14 * 60,
        }
    )
    rows = []
    t = datetime(2025, 1, 6, 9, 15)
    for i in range(40):
        rows.append(
            {
                "timestamp": t,
                "open": 100.0,
                "high": 100.5,
                "low": 99.5,
                "close": 100.2,
                "volume": 50000,
                "atr": 0.5,
                "ema5": 99.0,
                "ema13": 98.0,
                "vwap": 99.0,
                "or_high": 100.3,
                "or_low": 100.0,
                "vol_avg8": 10000,
            }
        )
        t += timedelta(minutes=5)
    df = pd.DataFrame(rows)
    df.loc[20, "timestamp"] = datetime(2025, 1, 6, 10, 30)
    df.loc[20, "close"] = 101.0
    assert s.try_entry(df, 20, traded_today=False) is None
    assert s.last_reject_reason == "OR_WIDTH_FILTER_FAILED"


def test_variation_packs_include_a_through_h():
    orb = orb_variations()
    vwap = vwap_orb_variations()
    for letter in "ABCDEFGH":
        assert any(k.startswith(f"{letter}_") for k in orb)
        assert any(k.startswith(f"{letter}_") for k in vwap)
    assert orb["A_baseline"]["stop_mode"] == "FIXED_PERCENT"
    assert vwap["A_baseline"]["breakout_buffer_pct"] == 0.0
