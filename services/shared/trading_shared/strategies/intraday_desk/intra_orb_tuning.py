"""INTRA-ORB (OpeningRangeBreakout) tunable defaults for equity cash."""

from __future__ import annotations

from datetime import time
from typing import Any

# Nifty 50 equity cash ORB — OFAT on DB 5m (2026-06→08), active breakout names.
# Defaults preserve the current selective profile. New knobs default to current
# behavior so live/backtest stay backward compatible until variants are enabled.
INTRA_ORB_DEFAULTS: dict[str, Any] = {
    "or_start_min": 9 * 60 + 15,  # 09:15
    "or_end_min": 9 * 60 + 55,  # 09:55
    "entry_start_min": 9 * 60 + 55,
    "entry_end_min": 10 * 60 + 30,  # latest_entry_time alias
    "latest_entry_time_min": 10 * 60 + 30,
    "force_exit_min": 15 * 60,  # 15:00
    "min_or_width_pct": 0.20,
    "max_or_width_pct": 1.20,
    "breakout_buffer_pct": 0.15,  # confirmed close > OR_High * (1 + buffer/100)
    "require_confirmed_close": True,
    "vol_mult": 1.0,
    "vol_lookback": 10,
    "require_vol_rising": False,
    "ema_period": 34,
    # Trend filter (aliases keep older `ema_slope` working)
    "require_price_above_ema34": True,
    "require_ema34_slope_positive": False,
    "ema_slope": False,  # legacy alias → require_ema34_slope_positive
    "ema_slope_lookback": 1,
    "ema_min_dist_pct": 0.0,
    "first_breakout_mode": "prev_close_inside",
    "candle_body_min": 0.60,
    "require_high_break": False,
    # Stop: FIXED_PERCENT keeps 0.20% default; ATR / OR_STRUCTURE opt-in
    "stop_mode": "FIXED_PERCENT",
    "stop_method": "pct",  # legacy alias of stop_mode
    "stop_pct": 0.20,
    "stop_atr_mult": 1.0,
    "atr_period": 14,
    "minimum_stop_pct": 0.0,
    "maximum_stop_pct": 0.40,
    "max_risk_pct": 0.40,  # legacy alias of maximum_stop_pct
    "min_rr": 3.0,
    "trail_after_r": 0.0,
    "trail_atr_mult": 0.0,
    "retest_mode": "off",
    "max_trades_per_day": 1,
    "risk_pct": 1.0,
    "enable_reject_logging": True,
}

INTRA_ORB_LEGACY: dict[str, Any] = {
    "or_start_min": 9 * 60 + 15,
    "or_end_min": 9 * 60 + 45,
    "entry_start_min": 9 * 60 + 45,
    "entry_end_min": 11 * 60 + 30,
    "latest_entry_time_min": 11 * 60 + 30,
    "force_exit_min": 15 * 60 + 15,
    "min_or_width_pct": 0.25,
    "max_or_width_pct": 1.60,
    "breakout_buffer_pct": 0.08,
    "require_confirmed_close": True,
    "vol_mult": 1.5,
    "vol_lookback": 20,
    "require_vol_rising": False,
    "ema_period": 21,
    "require_price_above_ema34": True,
    "require_ema34_slope_positive": False,
    "ema_slope": False,
    "ema_slope_lookback": 1,
    "ema_min_dist_pct": 0.0,
    "first_breakout_mode": "prev_close_inside",
    "candle_body_min": 0.0,
    "require_high_break": False,
    "stop_mode": "OR_STRUCTURE",
    "stop_method": "or_mid",
    "stop_pct": 0.40,
    "stop_atr_mult": 1.0,
    "atr_period": 14,
    "minimum_stop_pct": 0.0,
    "maximum_stop_pct": 0.80,
    "max_risk_pct": 0.80,
    "min_rr": 2.0,
    "trail_after_r": 0.0,
    "trail_atr_mult": 0.0,
    "retest_mode": "off",
    "max_trades_per_day": 1,
    "risk_pct": 1.0,
    "enable_reject_logging": True,
}

# Canonical stop_mode values used by strategy + variation scripts.
STOP_MODE_ALIASES: dict[str, str] = {
    "FIXED_PERCENT": "FIXED_PERCENT",
    "fixed_percent": "FIXED_PERCENT",
    "pct": "FIXED_PERCENT",
    "percent": "FIXED_PERCENT",
    "ATR": "ATR",
    "atr": "ATR",
    "OR_STRUCTURE": "OR_STRUCTURE",
    "or_structure": "OR_STRUCTURE",
    "or_low": "OR_STRUCTURE",
    "or_mid": "OR_MID",  # legacy mid-range stop
    "OR_MID": "OR_MID",
}


def normalize_stop_mode(raw: str | None, stop_method: str | None = None) -> str:
    """Map stop_mode / legacy stop_method to a canonical mode."""
    for candidate in (raw, stop_method):
        if candidate is None:
            continue
        key = str(candidate).strip()
        if key in STOP_MODE_ALIASES:
            return STOP_MODE_ALIASES[key]
        upper = key.upper()
        if upper in STOP_MODE_ALIASES:
            return STOP_MODE_ALIASES[upper]
    return "FIXED_PERCENT"


def merge_intra_orb_params(params: dict[str, Any] | None = None) -> dict[str, Any]:
    merged = dict(INTRA_ORB_DEFAULTS)
    if not params:
        return _finalize_orb_params(merged, set())
    nested = params.get("intra_orb") if isinstance(params.get("intra_orb"), dict) else {}
    caller_keys: set[str] = set()
    if nested:
        for k, v in nested.items():
            if v is not None:
                merged[k] = v
                caller_keys.add(k)
    for key, value in params.items():
        if value is None or key == "intra_orb":
            continue
        if key in merged or key.startswith(
            (
                "or_",
                "entry_",
                "latest_",
                "force_",
                "min_",
                "max_",
                "breakout_",
                "vol_",
                "ema_",
                "first_",
                "candle_",
                "stop_",
                "trail_",
                "retest_",
                "require_",
                "atr_",
                "risk_",
                "enable_",
            )
        ):
            merged[key] = value
            caller_keys.add(key)
    return _finalize_orb_params(merged, caller_keys)


def _finalize_orb_params(merged: dict[str, Any], caller_keys: set[str]) -> dict[str, Any]:
    # Alias latest_entry_time_min <-> entry_end_min without clobbering caller intent.
    if "latest_entry_time_min" in caller_keys and "entry_end_min" not in caller_keys:
        merged["entry_end_min"] = int(merged["latest_entry_time_min"])
    elif "entry_end_min" in caller_keys and "latest_entry_time_min" not in caller_keys:
        merged["latest_entry_time_min"] = int(merged["entry_end_min"])
    elif "latest_entry_time_min" in caller_keys and "entry_end_min" in caller_keys:
        # Both set: prefer latest_entry_time_min as the authoritative cutoff.
        merged["entry_end_min"] = int(merged["latest_entry_time_min"])
    else:
        merged["latest_entry_time_min"] = int(merged.get("entry_end_min") or merged["latest_entry_time_min"])
        merged["entry_end_min"] = int(merged["latest_entry_time_min"])

    # Slope: either flag enables the filter.
    if "ema_slope" in caller_keys and bool(merged.get("ema_slope")):
        merged["require_ema34_slope_positive"] = True
    if "require_ema34_slope_positive" in caller_keys and bool(merged.get("require_ema34_slope_positive")):
        merged["ema_slope"] = True
    elif bool(merged.get("ema_slope")) and "require_ema34_slope_positive" not in caller_keys:
        merged["require_ema34_slope_positive"] = True
    if bool(merged.get("require_ema34_slope_positive")):
        merged["ema_slope"] = True

    # Stop mode <-> method sync. Prefer stop_mode when caller set it; else stop_method.
    if "stop_mode" in caller_keys:
        mode = normalize_stop_mode(merged.get("stop_mode"), None)
    elif "stop_method" in caller_keys:
        mode = normalize_stop_mode(None, merged.get("stop_method"))
    else:
        mode = normalize_stop_mode(merged.get("stop_mode"), merged.get("stop_method"))
    merged["stop_mode"] = mode
    method_map = {
        "FIXED_PERCENT": "pct",
        "ATR": "atr",
        "OR_STRUCTURE": "or_low",
        "OR_MID": "or_mid",
    }
    merged["stop_method"] = method_map.get(mode, "pct")

    # Max stop distance aliases.
    if "maximum_stop_pct" in caller_keys:
        merged["max_risk_pct"] = float(merged["maximum_stop_pct"])
    elif "max_risk_pct" in caller_keys:
        merged["maximum_stop_pct"] = float(merged["max_risk_pct"])
    else:
        merged["max_risk_pct"] = float(merged.get("maximum_stop_pct") or merged.get("max_risk_pct") or 0.40)
        merged["maximum_stop_pct"] = float(merged["max_risk_pct"])

    return merged


def minutes_to_time(minutes: int) -> time:
    minutes = int(minutes)
    return time(minutes // 60, minutes % 60)
