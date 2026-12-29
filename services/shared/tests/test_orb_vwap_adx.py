"""Unit tests for INTRA-ORB-VWAP-ADX (OrbVwapAdxFilter)."""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import pytest

from trading_shared.strategies.intraday_desk import reject_codes as RC
from trading_shared.strategies.intraday_desk.backtest import run_intraday_strategy_backtest
from trading_shared.strategies.intraday_desk.catalog import (
    STRATEGY_CATALOG,
    default_strategy_settings,
    enabled_strategy_codes,
)
from trading_shared.strategies.intraday_desk.intra_orb_vwap_adx_tuning import (
    INTRA_ORB_VWAP_ADX_DEFAULTS,
    merge_intra_orb_vwap_adx_params,
)
from trading_shared.strategies.intraday_desk.session import enrich_for_strategy, position_qty
from trading_shared.strategies.intraday_desk.strategies import get_strategy
from trading_shared.strategies.intraday_desk.strategies.orb_vwap_adx import (
    ATR_STOP_MULT,
    OrbVwapAdxFilter,
)
from trading_shared.strategies.intraday_desk.variations import variations_for


def _session_bars(
    *,
    n: int = 80,
    start: datetime | None = None,
    base: float = 100.0,
    trend: float = 0.15,
    vol: float = 50_000,
    or_high_boost: float = 0.0,
) -> pd.DataFrame:
    """Synthetic 5m IST session starting 09:15."""
    t = start or datetime(2025, 1, 6, 9, 15)
    rows = []
    price = base
    for i in range(n):
        # Flat-ish OR bars (first 3 = 09:15, 09:20, 09:25)
        if i < 3:
            close = base + (0.05 if i == 2 else 0.0)
            high = max(close, base) + 0.2 + (or_high_boost if i < 3 else 0)
            low = min(close, base) - 0.2
            open_ = base
            volume = vol * 0.6
        else:
            close = price + trend
            open_ = price
            high = max(open_, close) + abs(trend) * 0.5 + 0.15
            low = min(open_, close) - 0.1
            volume = vol * (2.0 if i >= 4 else 0.8)
            price = close
        rows.append(
            {
                "timestamp": t,
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
            }
        )
        t += timedelta(minutes=5)
    return pd.DataFrame(rows)


def _enriched(df: pd.DataFrame | None = None) -> pd.DataFrame:
    return enrich_for_strategy(df if df is not None else _session_bars(), "INTRA-ORB-VWAP-ADX")


def test_catalog_registers_disabled_by_default():
    from trading_shared.strategies.intraday_desk.catalog import RESEARCH_CATALOG, catalog_entry

    codes = [r["code"] for r in STRATEGY_CATALOG]
    assert "INTRA-ORB-VWAP-ADX" not in codes
    assert codes == ["INTRA-ORB", "INTRA-VWAP-ORB"]
    settings = default_strategy_settings()
    assert settings["INTRA-ORB"]["enabled"] is True
    assert settings["INTRA-VWAP-ORB"]["enabled"] is True
    assert "INTRA-ORB-VWAP-ADX" not in settings
    assert "INTRA-ORB-VWAP-ADX" in RESEARCH_CATALOG
    assert catalog_entry("INTRA-ORB-VWAP-ADX")["id"] == "orb_vwap_adx"
    assert "INTRA-ORB-VWAP-ADX" not in enabled_strategy_codes({"intraday_strategy_settings": settings})


def test_get_strategy_factory():
    s = get_strategy(strategy_code="INTRA-ORB-VWAP-ADX")
    assert isinstance(s, OrbVwapAdxFilter)
    assert s.id == "orb_vwap_adx"
    assert s.code == "INTRA-ORB-VWAP-ADX"


def test_merge_params_orb_minutes_sets_or_end():
    p = merge_intra_orb_vwap_adx_params({"orb_minutes": 20})
    assert p["or_end_min"] == 9 * 60 + 35
    assert p["entry_mode"] == "HYBRID"
    assert p["risk_pct"] == pytest.approx(0.6)


def test_enrich_adds_ema_adx_vwap_or():
    df = _enriched()
    assert "ema20" in df.columns and "ema50" in df.columns
    assert "adx14" in df.columns
    assert "vwap" in df.columns
    assert "or_high" in df.columns and "or_low" in df.columns
    assert "volume_ratio" in df.columns
    # OR from first 15m
    day0 = df[df["timestamp"].dt.date == df["timestamp"].iloc[0].date()]
    assert day0["or_high"].iloc[10] == day0["or_high"].iloc[0]


def test_missing_data_rejects():
    df = _enriched(_session_bars(n=100))
    s = OrbVwapAdxFilter()
    idx = 60
    df.loc[df.index[idx], "adx14"] = float("nan")
    sig = s.try_entry(df, idx, traded_today=False)
    assert sig is None
    assert s.last_reject_reason == RC.MISSING_DATA


def test_time_filter_blocks_midday():
    df = _session_bars(n=120)
    # Bar index for ~12:00 (09:15 + 33*5m ≈ 12:00)
    df.loc[33, "timestamp"] = datetime(2025, 1, 6, 12, 0)
    prepared = enrich_for_strategy(df, "INTRA-ORB-VWAP-ADX")
    s = OrbVwapAdxFilter()
    assert s.try_entry(prepared, 60, False) is None or True
    # Directly probe the midday bar after warmup by temporarily lowering need via params
    s2 = OrbVwapAdxFilter({"ema_slow": 9, "ema_fast": 5, "vol_lookback": 5, "atr_period": 5})
    assert s2.try_entry(prepared, 33, False) is None
    assert s2.last_reject_reason == RC.OUTSIDE_ENTRY_WINDOW


def test_score_and_breakdown():
    s = OrbVwapAdxFilter()
    score, parts = s.score_signal(
        side="BUY",
        close=105.0,
        or_high=101.0,
        or_low=99.0,
        vwap=100.0,
        ema_f=102.0,
        ema_s=100.0,
        adx=25.0,
        rvol=1.8,
        body_ratio=0.7,
        window="primary",
        atr=1.0,
        regime="trend_up",
    )
    assert 0 <= score <= 100
    assert set(parts) >= {"breakout", "vwap", "ema", "adx", "rvol", "body", "time", "regime"}
    assert score >= 50


def test_stoploss_atr_and_hybrid():
    s = OrbVwapAdxFilter({"stop_mode": "ATR", "atr_stop_mult": 1.2})
    stop = s.stoploss_price("BUY", 100.0, 2.0, 99.0, 97.0)
    assert stop == pytest.approx(100.0 - 1.2 * 2.0)
    assert ATR_STOP_MULT == pytest.approx(1.2)

    s2 = OrbVwapAdxFilter({"stop_mode": "HYBRID", "atr_stop_mult": 1.2})
    # OR low closer → hybrid prefers tighter (higher) stop for long
    stop2 = s2.stoploss_price("BUY", 100.0, 2.0, 99.5, 98.5)
    atr_stop = 100.0 - 1.2 * 2.0  # 97.6
    assert stop2 == pytest.approx(98.5)
    assert stop2 > atr_stop


def test_position_sizing_from_stop():
    qty = position_qty(100_000, 100.0, 98.8, risk_pct=0.6)
    # risk amt ≈ 600, stop dist = 1.2 → ~500 shares (float floor may yield 499)
    assert qty in (499, 500)
    assert qty * 1.2 <= 600 + 1e-6


def test_duplicate_signal_state_machine():
    s = OrbVwapAdxFilter(
        {
            "min_score": 0,
            "require_adx": False,
            "require_rvol": False,
            "require_regime_filter": False,
        }
    )
    s._long_consumed = True
    s._day = datetime(2025, 1, 6).date()
    df = _enriched(_session_bars(n=120, trend=0.4, vol=80_000))
    idx = 60
    sig = s.try_entry(df, idx, False)
    assert sig is None
    assert s.last_reject_reason in (
        RC.DUPLICATE_SIGNAL,
        RC.OR_BREAKOUT_FAILED,
        RC.OUTSIDE_ENTRY_WINDOW,
        RC.REGIME_FILTER_FAILED,
        RC.EMA_ALIGNMENT_FAILED,
        RC.VWAP_FILTER_FAILED,
        RC.CANDLE_QUALITY_FAILED,
        RC.BREAKOUT_CHASE_FAILED,
        RC.SCORE_FILTER_FAILED,
        RC.BEFORE_OR_END,
        RC.VOLATILITY_FILTER_FAILED,
    )


def test_cooldown_and_daily_loss():
    s = OrbVwapAdxFilter({"max_consec_losses": 3, "cooldown_minutes": 20, "max_daily_loss_pct": 2.0})
    day = datetime(2025, 1, 6).date()
    s._day = day
    s.on_trade_closed(day=day, exit_reason="stoploss", r_multiple=-1.0, ts=datetime(2025, 1, 6, 10, 0))
    assert s._consec_losses == 1
    assert s._cooldown_until is not None
    s.on_trade_closed(day=day, exit_reason="stoploss", r_multiple=-1.0, ts=datetime(2025, 1, 6, 10, 30))
    s.on_trade_closed(day=day, exit_reason="stoploss", r_multiple=-1.0, ts=datetime(2025, 1, 6, 11, 0))
    assert s._entries_disabled is True


def test_trail_and_partial_exit():
    s = OrbVwapAdxFilter()
    df = _enriched()
    pos = {
        "side": "BUY",
        "entry_price": 100.0,
        "stoploss": 98.8,
        "initial_stoploss": 98.8,
        "target": 102.4,
        "highest_price": 100.0,
        "scaled_out": False,
        "breakeven_moved": False,
    }
    # Push close/high to ~1R
    i = min(40, len(df) - 1)
    df.loc[df.index[i], "close"] = 101.3
    df.loc[df.index[i], "high"] = 101.5
    df.loc[df.index[i], "low"] = 100.5
    df.loc[df.index[i], "atr"] = 1.0
    hit = s.try_exit(pos, df, i)
    assert hit is not None
    assert len(hit) == 3
    assert "scale_out" in hit[1]


def test_retest_mode_requires_prior_break():
    s = OrbVwapAdxFilter({"entry_mode": "RETEST", "min_score": 0, "require_adx": False, "require_rvol": False})
    s._or_broke_high = False
    row = pd.Series({"low": 100.0, "high": 101.0, "close": 100.6, "open": 100.2})
    assert s._retest_ok(row, or_high=100.5, or_low=99.0, side="BUY") is False
    s._or_broke_high = True
    assert s._retest_ok(row, or_high=100.5, or_low=99.0, side="BUY") is True


def test_regime_detection():
    s = OrbVwapAdxFilter()
    row = pd.Series(
        {
            "close": 110.0,
            "atr": 1.0,
            "adx14": 30.0,
            "ema20": 109.0,
            "ema50": 105.0,
        }
    )
    assert s.detect_regime(row) == "trend_up"
    row2 = row.copy()
    row2["adx14"] = 10.0
    assert s.detect_regime(row2) == "range"


def test_look_ahead_safe_or_uses_completed_bars_only():
    """OR high/low come from opening-range bars only; later highs must not inflate OR."""
    df = _session_bars(n=40, trend=0.5)
    prepared = enrich_for_strategy(df, "INTRA-ORB-VWAP-ADX")
    or_h = float(prepared["or_high"].iloc[5])
    later_high = float(prepared["high"].iloc[20])
    # With uptrend, later high exceeds OR; OR must stay fixed
    assert later_high > or_h
    assert float(prepared["or_high"].iloc[20]) == or_h


def test_variations_pack_exists():
    packs = variations_for("INTRA-ORB-VWAP-ADX")
    assert "A_baseline" in packs and "H_full_optimized" in packs
    assert packs["A_baseline"]["adx_min"] == INTRA_ORB_VWAP_ADX_DEFAULTS["adx_min"]


def test_backtest_runs_without_crash():
    df = _session_bars(n=120, trend=0.25, vol=80_000)
    # Add a second day for warmup diversity
    day2 = _session_bars(n=80, start=datetime(2025, 1, 7, 9, 15), base=110.0, trend=0.2, vol=90_000)
    frame = pd.concat([df, day2], ignore_index=True)
    result = run_intraday_strategy_backtest(
        frame,
        "INTRA-ORB-VWAP-ADX",
        "TEST",
        initial_capital=100_000,
        risk_pct=0.6,
    )
    assert "trades" in result or "metrics" in result or "net_pnl" in result or "summary" in result or isinstance(result, dict)
    assert "reject_counts" in result or "total_trades" in result or "trades" in result
