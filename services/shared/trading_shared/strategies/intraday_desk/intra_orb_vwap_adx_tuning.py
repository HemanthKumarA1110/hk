"""INTRA-ORB-VWAP-ADX tunable defaults (disabled for live by catalog default)."""

from __future__ import annotations

from datetime import time
from typing import Any

# Robustness-first defaults: controlled risk, not max BT profit.
INTRA_ORB_VWAP_ADX_DEFAULTS: dict[str, Any] = {
    "orb_minutes": 15,
    "or_end_min": 9 * 60 + 30,  # 09:30 after 15m OR from 09:15
    "ema_fast": 20,
    "ema_slow": 50,
    "adx_period": 14,
    "adx_min": 20.0,
    "rvol_min": 1.3,
    "vol_lookback": 20,
    "atr_period": 14,
    "max_breakout_atr": 0.75,
    "min_atr_pct": 0.05,
    "max_atr_pct": 2.5,
    "min_body_ratio": 0.50,
    "require_wick_filter": False,
    "max_upper_wick_ratio": 0.35,
    "max_lower_wick_ratio": 0.35,
    "entry_mode": "HYBRID",  # BREAKOUT | RETEST | HYBRID
    "min_score": 75,
    "primary_start_min": 9 * 60 + 30,
    "primary_end_min": 11 * 60 + 30,
    "secondary_start_min": 13 * 60 + 30,
    "secondary_end_min": 14 * 60 + 45,
    "avoid_midday": True,
    "midday_start_min": 11 * 60 + 30,
    "midday_end_min": 13 * 60 + 30,
    "force_exit_min": 15 * 60 + 15,
    "latest_entry_min": 14 * 60 + 45,
    "stop_mode": "HYBRID",  # ATR | STRUCTURE | HYBRID
    "atr_stop_mult": 1.2,
    "structure_lookback": 5,
    "stop_buffer_pct": 0.0,
    "minimum_stop_pct": 0.0,
    "maximum_stop_pct": 0.0,
    "risk_pct": 0.60,  # mid of 0.5–0.75% band
    "target_r": 2.0,
    "partial_exit_enabled": True,
    "partial_exit_pct": 0.5,
    "partial_exit_r": 1.0,
    "breakeven_trigger_r": 1.0,
    "enable_breakeven": True,
    "breakeven_buffer_pct": 0.0,
    "trail_atr_mult": 1.5,
    "trail_activation_r": 1.0,
    "max_daily_loss_pct": 2.0,
    "max_consec_losses": 3,
    "max_trades_per_day": 3,
    "cooldown_minutes": 20,
    "require_confirmed_close": True,
    "breakout_buffer_pct": 0.0,
    "require_vwap": True,
    "require_ema_alignment": True,
    "require_adx": True,
    "require_rvol": True,
    "require_regime_filter": True,
    "allow_range_regime": False,
    "allow_high_vol_regime": True,
    "allow_low_vol_regime": False,
    "market_confirmation": False,  # optional Nifty confirm; fail-open if missing
    "long_only": False,
    "enable_reject_logging": True,
}


def minutes_to_time(total_minutes: int) -> time:
    total_minutes = int(total_minutes) % (24 * 60)
    return time(total_minutes // 60, total_minutes % 60)


def merge_intra_orb_vwap_adx_params(params: dict[str, Any] | None = None) -> dict[str, Any]:
    merged = dict(INTRA_ORB_VWAP_ADX_DEFAULTS)
    if not params:
        return _finalize(merged, set())
    nested = params.get("intra_orb_vwap_adx") if isinstance(params.get("intra_orb_vwap_adx"), dict) else {}
    caller_keys: set[str] = set()
    if nested:
        for k, v in nested.items():
            if v is not None:
                merged[k] = v
                caller_keys.add(k)
    for key, value in params.items():
        if value is None or key == "intra_orb_vwap_adx":
            continue
        if key in merged or key.startswith(
            (
                "orb_",
                "or_",
                "ema_",
                "adx_",
                "rvol_",
                "vol_",
                "atr_",
                "max_",
                "min_",
                "require_",
                "allow_",
                "entry_",
                "primary_",
                "secondary_",
                "avoid_",
                "midday_",
                "force_",
                "latest_",
                "stop_",
                "structure_",
                "risk_",
                "target_",
                "partial_",
                "breakeven_",
                "trail_",
                "cooldown_",
                "breakout_",
                "market_",
                "long_",
                "enable_",
            )
        ):
            merged[key] = value
            caller_keys.add(key)
    return _finalize(merged, caller_keys)


def _finalize(merged: dict[str, Any], caller_keys: set[str]) -> dict[str, Any]:
    # Keep OR end aligned with orb_minutes from 09:15 when caller sets orb_minutes alone.
    if "orb_minutes" in caller_keys and "or_end_min" not in caller_keys:
        merged["or_end_min"] = 9 * 60 + 15 + int(merged["orb_minutes"])
    mode = str(merged.get("entry_mode") or "HYBRID").upper()
    if mode not in ("BREAKOUT", "RETEST", "HYBRID"):
        mode = "HYBRID"
    merged["entry_mode"] = mode
    stop_mode = str(merged.get("stop_mode") or "HYBRID").upper()
    if stop_mode not in ("ATR", "STRUCTURE", "HYBRID"):
        stop_mode = "HYBRID"
    merged["stop_mode"] = stop_mode
    risk = float(merged.get("risk_pct") or 0.6)
    merged["risk_pct"] = max(0.1, min(risk, 5.0))
    return merged
