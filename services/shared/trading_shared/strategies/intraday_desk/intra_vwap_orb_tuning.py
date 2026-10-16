"""INTRA-VWAP-ORB (VwapOrbTrendFilter) tunable defaults for equity cash."""

from __future__ import annotations

from datetime import time
from typing import Any

# OFAT + walk-forward on Angel One 5m (2026-02-14→2026-08-13, 8 Nifty names).
# New knobs default to current live behavior for backward compatibility.
INTRA_VWAP_ORB_DEFAULTS: dict[str, Any] = {
    "ema_fast": 5,
    "ema_slow": 13,
    "atr_period": 14,
    "vol_lookback": 8,
    "vol_mult": 1.35,
    "atr_stop_mult": 1.5,
    "atr_multiplier": 1.5,  # alias of atr_stop_mult
    "stop_buffer_pct": 0.0,
    "minimum_stop_pct": 0.0,
    "maximum_stop_pct": 0.0,  # 0 = disabled (current behavior)
    "breakeven_atr_mult": 1.5,
    "enable_breakeven": True,
    "breakeven_trigger_r": 0.0,  # 0 = use ATR trigger (current); >0 uses R multiple
    "breakeven_buffer_pct": 0.0,
    "scale_out_r": 1.0,
    "partial_exit_enabled": True,
    "partial_exit_pct": 0.5,
    "partial_exit_r": 1.0,  # alias of scale_out_r when set
    "trail_activation_r": 1.0,  # trail only after this R (and after partial when enabled)
    "trail_ema_period": 5,  # 5 / 8 / 13
    "require_vwap_filter": True,
    "require_ema_alignment": True,
    "require_ema_slope": False,
    "ema_slope_lookback": 1,
    "min_ema_separation_pct": 0.0,
    "breakout_buffer_pct": 0.0,  # confirmed OR breakout buffer (0 = current)
    "require_confirmed_close": True,
    "enable_volatility_filter": False,
    "min_atr_pct": 0.0,
    "min_or_width_pct": 0.0,
    "max_or_width_pct": 0.0,  # 0 = no max when filter off / unset
    "risk_pct": 1.0,
    "max_trades_per_day": 1,
    "max_consec_stops": 1,
    "or_end_min": 9 * 60 + 30,  # 09:30
    "entry_start_min": 9 * 60 + 30,
    "entry_end_min": 14 * 60,  # 14:00
    "latest_entry_time_min": 14 * 60,
    "force_exit_min": 15 * 60 + 15,
    "long_only": False,
    "enable_reject_logging": True,
}

INTRA_VWAP_ORB_LEGACY: dict[str, Any] = {
    "ema_fast": 9,
    "ema_slow": 21,
    "atr_period": 14,
    "vol_lookback": 10,
    "vol_mult": 1.5,
    "atr_stop_mult": 1.5,
    "atr_multiplier": 1.5,
    "stop_buffer_pct": 0.0,
    "minimum_stop_pct": 0.0,
    "maximum_stop_pct": 0.0,
    "breakeven_atr_mult": 1.0,
    "enable_breakeven": True,
    "breakeven_trigger_r": 0.0,
    "breakeven_buffer_pct": 0.0,
    "scale_out_r": 1.5,
    "partial_exit_enabled": True,
    "partial_exit_pct": 0.5,
    "partial_exit_r": 1.5,
    "trail_activation_r": 1.5,
    "trail_ema_period": 9,
    "require_vwap_filter": True,
    "require_ema_alignment": True,
    "require_ema_slope": False,
    "ema_slope_lookback": 1,
    "min_ema_separation_pct": 0.0,
    "breakout_buffer_pct": 0.0,
    "require_confirmed_close": True,
    "enable_volatility_filter": False,
    "min_atr_pct": 0.0,
    "min_or_width_pct": 0.0,
    "max_or_width_pct": 0.0,
    "risk_pct": 1.0,
    "max_trades_per_day": 2,
    "max_consec_stops": 2,
    "or_end_min": 9 * 60 + 30,
    "entry_start_min": 9 * 60 + 20,
    "entry_end_min": 14 * 60 + 45,
    "latest_entry_time_min": 14 * 60 + 45,
    "force_exit_min": 15 * 60 + 15,
    "long_only": False,
    "enable_reject_logging": True,
}


def minutes_to_time(total_minutes: int) -> time:
    total_minutes = int(total_minutes) % (24 * 60)
    return time(total_minutes // 60, total_minutes % 60)


def merge_intra_vwap_orb_params(params: dict[str, Any] | None = None) -> dict[str, Any]:
    merged = dict(INTRA_VWAP_ORB_DEFAULTS)
    if not params:
        return _finalize_vwap_params(merged, set())
    nested = params.get("intra_vwap_orb") if isinstance(params.get("intra_vwap_orb"), dict) else {}
    caller_keys: set[str] = set()
    if nested:
        for k, v in nested.items():
            if v is not None:
                merged[k] = v
                caller_keys.add(k)
    for key, value in params.items():
        if value is None or key == "intra_vwap_orb":
            continue
        if key in merged or key.startswith(
            (
                "ema_",
                "atr_",
                "vol_",
                "breakeven_",
                "scale_",
                "partial_",
                "trail_",
                "risk_",
                "max_",
                "min_",
                "or_",
                "entry_",
                "latest_",
                "force_",
                "long_",
                "require_",
                "enable_",
                "breakout_",
                "stop_",
            )
        ):
            merged[key] = value
            caller_keys.add(key)
    return _finalize_vwap_params(merged, caller_keys)


def _finalize_vwap_params(merged: dict[str, Any], caller_keys: set[str]) -> dict[str, Any]:
    if "latest_entry_time_min" in caller_keys and "entry_end_min" not in caller_keys:
        merged["entry_end_min"] = int(merged["latest_entry_time_min"])
    elif "entry_end_min" in caller_keys and "latest_entry_time_min" not in caller_keys:
        merged["latest_entry_time_min"] = int(merged["entry_end_min"])
    elif "latest_entry_time_min" in caller_keys and "entry_end_min" in caller_keys:
        merged["entry_end_min"] = int(merged["latest_entry_time_min"])
    else:
        merged["latest_entry_time_min"] = int(merged.get("entry_end_min") or merged["latest_entry_time_min"])
        merged["entry_end_min"] = int(merged["latest_entry_time_min"])

    # ATR stop mult aliases
    if "atr_multiplier" in caller_keys and "atr_stop_mult" not in caller_keys:
        merged["atr_stop_mult"] = float(merged["atr_multiplier"])
    else:
        merged["atr_multiplier"] = float(merged.get("atr_stop_mult") or merged.get("atr_multiplier") or 1.5)

    # Partial exit R aliases
    if "partial_exit_r" in caller_keys and "scale_out_r" not in caller_keys:
        merged["scale_out_r"] = float(merged["partial_exit_r"])
    else:
        merged["partial_exit_r"] = float(merged.get("scale_out_r") or merged.get("partial_exit_r") or 1.0)

    trail_period = int(merged.get("trail_ema_period") or merged.get("ema_fast") or 5)
    if trail_period not in (5, 8, 13):
        # Allow custom but clamp unsupported UI values to nearest of 5/8/13 only when far off.
        trail_period = max(2, trail_period)
    merged["trail_ema_period"] = trail_period

    return merged
