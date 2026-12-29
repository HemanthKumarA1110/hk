"""A–H parameter variation presets for intraday desk comparison backtests.

Defaults (A) preserve current production behavior. Later letters layer optional
robustness filters for independent evaluation — they are NOT auto-enabled live.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from trading_shared.strategies.intraday_desk.intra_orb_tuning import INTRA_ORB_DEFAULTS
from trading_shared.strategies.intraday_desk.intra_orb_vwap_adx_tuning import INTRA_ORB_VWAP_ADX_DEFAULTS
from trading_shared.strategies.intraday_desk.intra_vwap_orb_tuning import INTRA_VWAP_ORB_DEFAULTS


def _orb_base() -> dict[str, Any]:
    return dict(INTRA_ORB_DEFAULTS)


def _vwap_base() -> dict[str, Any]:
    return dict(INTRA_VWAP_ORB_DEFAULTS)


def orb_variations() -> dict[str, dict[str, Any]]:
    """Named variation packs for INTRA-ORB."""
    a = _orb_base()
    b = deepcopy(a)
    b.update({"require_confirmed_close": True, "breakout_buffer_pct": max(float(a["breakout_buffer_pct"]), 0.05)})
    c = deepcopy(b)
    c.update({"require_price_above_ema34": True, "require_ema34_slope_positive": True, "ema_slope_lookback": 3})
    d = deepcopy(c)
    d.update({"stop_mode": "ATR", "stop_atr_mult": 1.0, "minimum_stop_pct": 0.10, "maximum_stop_pct": 0.50})
    e = deepcopy(d)
    e.update({"min_or_width_pct": 0.25, "max_or_width_pct": 1.00})  # tighter OR width as vol proxy
    f = deepcopy(e)
    f.update({"min_rr": 2.0, "trail_after_r": 1.5, "trail_atr_mult": 1.0})
    g = deepcopy(f)
    g.update({"trail_after_r": 1.0, "trail_atr_mult": 0.75, "entry_end_min": 13 * 60 + 30, "latest_entry_time_min": 13 * 60 + 30})
    h = deepcopy(g)
    h.update(
        {
            "stop_mode": "OR_STRUCTURE",
            "require_ema34_slope_positive": True,
            "ema_slope_lookback": 3,
            "breakout_buffer_pct": 0.10,
            "candle_body_min": 0.55,
            "max_trades_per_day": 1,
        }
    )
    return {
        "A_baseline": a,
        "B_confirmed_breakout": b,
        "C_trend_filter": c,
        "D_dynamic_stop": d,
        "E_vol_filter": e,
        "F_profit_taking": f,
        "G_trail_variant": g,
        "H_full_optimized": h,
    }


def vwap_orb_variations() -> dict[str, dict[str, Any]]:
    """Named variation packs for INTRA-VWAP-ORB."""
    a = _vwap_base()
    b = deepcopy(a)
    b.update({"require_confirmed_close": True, "breakout_buffer_pct": 0.05})
    c = deepcopy(b)
    c.update({"require_ema_alignment": True, "require_ema_slope": True, "ema_slope_lookback": 2, "min_ema_separation_pct": 0.05})
    d = deepcopy(c)
    d.update({"atr_multiplier": 1.25, "atr_stop_mult": 1.25, "minimum_stop_pct": 0.10, "maximum_stop_pct": 0.60, "stop_buffer_pct": 0.02})
    e = deepcopy(d)
    e.update({"enable_volatility_filter": True, "min_atr_pct": 0.08, "min_or_width_pct": 0.15, "max_or_width_pct": 1.20})
    f = deepcopy(e)
    f.update({"partial_exit_enabled": True, "partial_exit_pct": 0.5, "partial_exit_r": 1.0, "scale_out_r": 1.0})
    g = deepcopy(f)
    g.update({"trail_activation_r": 1.0, "trail_ema_period": 8, "enable_breakeven": True, "breakeven_trigger_r": 1.0, "breakeven_buffer_pct": 0.02})
    h = deepcopy(g)
    h.update(
        {
            "breakout_buffer_pct": 0.05,
            "require_ema_slope": True,
            "min_ema_separation_pct": 0.08,
            "enable_volatility_filter": True,
            "min_atr_pct": 0.10,
            "trail_ema_period": 13,
            "latest_entry_time_min": 14 * 60,
            "max_trades_per_day": 1,
        }
    )
    return {
        "A_baseline": a,
        "B_confirmed_breakout": b,
        "C_trend_filter": c,
        "D_dynamic_stop": d,
        "E_vol_filter": e,
        "F_profit_taking": f,
        "G_trail_variant": g,
        "H_full_optimized": h,
    }


def orb_vwap_adx_variations() -> dict[str, dict[str, Any]]:
    """Named variation packs for INTRA-ORB-VWAP-ADX (research only)."""
    a = dict(INTRA_ORB_VWAP_ADX_DEFAULTS)
    b = deepcopy(a)
    b.update({"entry_mode": "BREAKOUT", "breakout_buffer_pct": 0.05})
    c = deepcopy(b)
    c.update({"adx_min": 25.0, "rvol_min": 1.5, "min_score": 80})
    d = deepcopy(c)
    d.update({"stop_mode": "ATR", "atr_stop_mult": 1.0, "minimum_stop_pct": 0.10, "maximum_stop_pct": 0.80})
    e = deepcopy(d)
    e.update({"min_atr_pct": 0.08, "max_atr_pct": 2.0, "max_breakout_atr": 0.50})
    f = deepcopy(e)
    f.update({"target_r": 2.5, "partial_exit_r": 1.0, "trail_atr_mult": 1.25})
    g = deepcopy(f)
    g.update({"entry_mode": "HYBRID", "require_wick_filter": True, "min_body_ratio": 0.55})
    h = deepcopy(g)
    h.update(
        {
            "adx_min": 22.0,
            "rvol_min": 1.4,
            "min_score": 78,
            "max_trades_per_day": 2,
            "risk_pct": 0.50,
            "secondary_end_min": 14 * 60 + 30,
        }
    )
    return {
        "A_baseline": a,
        "B_confirmed_breakout": b,
        "C_trend_filter": c,
        "D_dynamic_stop": d,
        "E_vol_filter": e,
        "F_profit_taking": f,
        "G_trail_variant": g,
        "H_full_optimized": h,
    }


def variations_for(strategy_code: str) -> dict[str, dict[str, Any]]:
    if strategy_code == "INTRA-ORB":
        return orb_variations()
    if strategy_code == "INTRA-VWAP-ORB":
        return vwap_orb_variations()
    if strategy_code == "INTRA-ORB-VWAP-ADX":
        return orb_vwap_adx_variations()
    raise ValueError(f"No variations for {strategy_code}")


VARIATION_LABELS = {
    "A_baseline": "Baseline (current defaults)",
    "B_confirmed_breakout": "Confirmed OR breakout + buffer",
    "C_trend_filter": "+ EMA trend / slope filters",
    "D_dynamic_stop": "+ dynamic / ATR stop + clamps",
    "E_vol_filter": "+ volatility / OR-width filter",
    "F_profit_taking": "+ profit-taking / RR tweak",
    "G_trail_variant": "+ trail / breakeven variant",
    "H_full_optimized": "Full optimized stack (candidate)",
}
