"""Layered exit helpers shared by strategies and live desk."""

from __future__ import annotations

from typing import Any

import pandas as pd


def layered_exit_check(
    position: dict[str, Any],
    df: pd.DataFrame,
    idx: int,
    *,
    target_r: float = 2.5,
    time_stop_fraction: float = 0.7,
) -> tuple[float, str] | None:
    """
    Generic layered exits (long-only), applied after strategy-specific logic if desired:
    1. Hard stop (low <= stoploss)
    2. Target at target_r * initial risk (uses initial_stop if present)
    3. Soft time stop: if past time_stop_fraction of max_hold and below entry → exit
    4. Max hold
    """
    if idx < 0 or idx >= len(df):
        return None
    row = df.iloc[idx]
    close = float(row["close"])
    open_px = float(row.get("open") or close)
    low_px = float(row["low"])
    entry = float(position.get("entry_price") or position.get("entry") or 0)
    stop = float(position.get("stoploss") or 0)
    initial_stop = float(position.get("initial_stop") or stop)
    entry_idx = int(position.get("entry_idx") or idx)
    max_hold = int(position.get("max_hold_days") or 60)
    held = idx - entry_idx

    # Long stop: wick-to-stop fills at stop; gap-through fills at the open (worse).
    if stop > 0 and low_px <= stop:
        fill = open_px if open_px <= stop else stop
        return float(fill), "hard_stop"

    risk = entry - initial_stop
    if risk > 0 and close >= entry + target_r * risk:
        return close, "target_r"

    if max_hold > 0 and held >= int(max_hold * time_stop_fraction) and close < entry:
        return close, "time_stop_underwater"

    if held >= max_hold:
        return close, "max_hold"

    return None


def update_trailing_layers(
    position: dict[str, Any],
    row: pd.Series,
    *,
    breakeven_r: float | None = None,
) -> None:
    """Tighten stop via chandelier or pct trail; never loosen.

    Legacy behaviour (breakeven_r is None):
      - chandelier strategies: trail only (no breakeven) — preserves SWING-BO-ATR
      - pct-trail strategies: breakeven at +1R after trail

    When breakeven_r is set (e.g. 1.5 for SWING-TREND-PULLBACK), apply that
    multiple after trailing regardless of chandelier.
    """
    close = float(row["close"])
    peak = max(float(position.get("peak_close") or position.get("entry_price") or close), close)
    position["peak_close"] = peak
    current_stop = float(position.get("stoploss") or 0)

    if position.get("use_chandelier"):
        atr_val = float(row.get("atr14") or 0)
        if atr_val > 0:
            mult = float(position.get("chandelier_atr_mult") or 3.0)
            trail = peak - mult * atr_val
            position["stoploss"] = max(current_stop, trail)
        if breakeven_r is None:
            return
        current_stop = float(position.get("stoploss") or 0)
    else:
        trail_pct = position.get("trailing_pct")
        if trail_pct:
            trail = peak * (1 - float(trail_pct) / 100)
            position["stoploss"] = max(current_stop, trail)

    # Breakeven after +R (default 1.0 when not using chandelier)
    entry = float(position.get("entry_price") or 0)
    initial_stop = float(position.get("initial_stop") or float(position.get("stoploss") or 0))
    risk = entry - initial_stop
    be_mult = float(breakeven_r) if breakeven_r is not None else 1.0
    if risk > 0 and be_mult > 0 and peak >= entry + be_mult * risk:
        position["stoploss"] = max(float(position["stoploss"]), entry)
