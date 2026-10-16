"""Market regime detection for swing desk (BULL / NEUTRAL / BEAR)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from trading_shared.strategies.swing_desk.session import enrich_swing_frame

REGIME_BULL = "BULL"
REGIME_NEUTRAL = "NEUTRAL"
REGIME_BEAR = "BEAR"


def detect_regime(nifty_df: pd.DataFrame | None) -> dict[str, Any]:
    """
    Classify regime from Nifty daily bars using EMA structure + slope.

    Rules (deterministic, no lookahead — uses only bars up to last close):
    - BULL: close > EMA50 > EMA200 and EMA50 rising
    - BEAR: close < EMA50 < EMA200 and EMA50 falling
    - NEUTRAL: otherwise
    """
    empty = {
        "regime": REGIME_NEUTRAL,
        "close": None,
        "ema50": None,
        "ema200": None,
        "ema50_slope": None,
        "reason": "insufficient_nifty_data",
    }
    if nifty_df is None or len(nifty_df) < 60:
        return empty

    df = enrich_swing_frame(nifty_df) if "ema200" not in nifty_df.columns else nifty_df
    if len(df) < 60 or "ema200" not in df.columns:
        return empty

    row = df.iloc[-1]
    prev = df.iloc[-6] if len(df) >= 6 else df.iloc[0]
    close = float(row["close"])
    ema50 = float(row["ema50"])
    ema200 = float(row["ema200"])
    prev_ema50 = float(prev["ema50"])
    slope = ema50 - prev_ema50

    if close > ema50 > ema200 and slope > 0:
        regime = REGIME_BULL
        reason = "price_above_ema50_above_ema200_rising"
    elif close < ema50 < ema200 and slope < 0:
        regime = REGIME_BEAR
        reason = "price_below_ema50_below_ema200_falling"
    else:
        regime = REGIME_NEUTRAL
        reason = "mixed_or_flat_structure"

    return {
        "regime": regime,
        "close": round(close, 2),
        "ema50": round(ema50, 2),
        "ema200": round(ema200, 2),
        "ema50_slope": round(slope, 4),
        "reason": reason,
    }


def regime_blocks_entry(regime_info: dict[str, Any], config: dict[str, Any]) -> tuple[bool, str]:
    """Return (blocked, reason)."""
    from trading_shared.strategies.swing_desk.config import regime_allows_entries

    regime = str(regime_info.get("regime") or REGIME_NEUTRAL)
    if not regime_allows_entries(config, regime):
        return True, f"regime_{regime}_blocks_entries"
    return False, ""
