"""ATR-based initial stops and volatility position sizing."""

from __future__ import annotations

from typing import Any

from trading_shared.strategies.swing_desk.config import DEFAULT_ATR_STOP_MULT, DEFAULT_RISK_PCT


def atr_stop(
    entry: float,
    atr: float,
    *,
    mult: float = DEFAULT_ATR_STOP_MULT,
    floor_stop: float | None = None,
) -> float:
    """Long-only initial stop = entry - mult * ATR, optionally floored by structure stop."""
    if entry <= 0 or atr <= 0:
        return 0.0
    stop = entry - float(mult) * float(atr)
    if floor_stop is not None and floor_stop > 0:
        # For longs, higher stop = tighter; take the more conservative (higher) of structure vs ATR
        # unless structure is above entry (invalid).
        if floor_stop < entry:
            stop = max(stop, float(floor_stop))
    return round(max(stop, 0.01), 2)


def risk_per_share(entry: float, stoploss: float) -> float:
    return max(float(entry) - float(stoploss), 0.0)


def volatility_position_qty(
    equity: float,
    entry: float,
    stoploss: float,
    *,
    risk_pct: float = DEFAULT_RISK_PCT,
    size_mult: float = 1.0,
    max_notional_pct: float | None = None,
) -> int:
    """
    Size so that (entry - stop) * qty ≈ equity * risk_pct/100 * size_mult.
    Optionally cap notional as % of equity.
    """
    if equity <= 0 or entry <= 0:
        return 0
    stop_dist = risk_per_share(entry, stoploss)
    if stop_dist <= 0:
        return 0
    risk_amount = equity * (float(risk_pct) / 100.0) * max(float(size_mult), 0.0)
    if risk_amount <= 0:
        return 0
    qty = int(risk_amount // stop_dist)
    if max_notional_pct is not None and max_notional_pct > 0:
        max_notional = equity * float(max_notional_pct) / 100.0
        cap_qty = int(max_notional // entry) if entry else 0
        qty = min(qty, cap_qty)
    return max(qty, 0)


def apply_atr_stop_to_signal(
    entry: float,
    atr: float,
    structural_stop: float | None,
    *,
    atr_mult: float = DEFAULT_ATR_STOP_MULT,
) -> dict[str, Any]:
    stop = atr_stop(entry, atr, mult=atr_mult, floor_stop=structural_stop)
    return {
        "entry": round(float(entry), 2),
        "stoploss": stop,
        "atr": round(float(atr), 4) if atr else 0.0,
        "atr_mult": float(atr_mult),
        "structural_stop": round(float(structural_stop), 2) if structural_stop else None,
        "risk_per_share": round(risk_per_share(entry, stop), 4),
    }
