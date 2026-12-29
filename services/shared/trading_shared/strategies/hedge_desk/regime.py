"""Market regime from existing indicator series. Unclear markets stay UNCERTAIN."""

from __future__ import annotations

from typing import Any

import pandas as pd

from trading_shared.strategies.hedge_desk.constants import (
    REGIME_SIDEWAYS,
    REGIME_STRONG_BEARISH,
    REGIME_STRONG_BULLISH,
    REGIME_TIGHT_RANGE,
    REGIME_UNCERTAIN,
    REGIME_VOL_CONTRACTION,
    REGIME_VOL_EXPANSION,
)
from trading_shared.strategies.swing_desk.session import atr
from trading_shared.strategies.ta import adx, ema, rsi, vwap


def features_from_frame(df: pd.DataFrame, *, vix: float | None = None, iv: float | None = None) -> dict[str, float]:
    if df is None or len(df) < 20:
        return {}
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    volume = df["volume"].astype(float) if "volume" in df.columns else pd.Series([1.0] * len(df))
    ema9 = float(ema(close, 9).iloc[-1])
    ema20 = float(ema(close, 20).iloc[-1])
    ema50 = float(ema(close, 50).iloc[-1]) if len(df) >= 50 else float(ema(close, min(20, len(df))).iloc[-1])
    rsi_v = float(rsi(close, 14).iloc[-1])
    adx_v = float(adx(high, low, close, 14).iloc[-1] or 0)
    atr_s = atr(df, 14)
    atr_now = float(atr_s.iloc[-1] or 0)
    atr_base = float(atr_s.tail(20).mean() or atr_now or 1)
    vwap_v = float(vwap(high, low, close, volume.replace(0, 1)).iloc[-1])
    vol_avg = float(volume.tail(20).mean() or 1)
    orb_high = float(high.head(min(15, len(df))).max())
    orb_low = float(low.head(min(15, len(df))).min())
    last = float(close.iloc[-1])
    return {
        "close": last,
        "vwap": vwap_v,
        "ema9": ema9,
        "ema20": ema20,
        "ema50": ema50,
        "rsi": rsi_v,
        "adx": adx_v,
        "atr": atr_now,
        "atr_ratio": atr_now / atr_base if atr_base else 1.0,
        "atr_pct": (atr_now / last * 100) if last else 0.0,
        "volume_ratio": float(volume.iloc[-1]) / vol_avg if vol_avg else 1.0,
        "orb_high": orb_high,
        "orb_low": orb_low,
        "vix": float(vix or 0),
        "iv": float(iv or 0),
    }


def detect_regime(features: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    if not features or float(features.get("close") or 0) <= 0:
        return {"regime": REGIME_UNCERTAIN, "reason": "missing market features"}
    close = float(features["close"])
    adx_v = float(features.get("adx") or 0)
    rsi_v = float(features.get("rsi") or 50)
    atr_pct = float(features.get("atr_pct") or 0)
    atr_ratio = float(features.get("atr_ratio") or 1)
    above = close > float(features.get("vwap") or close) and float(features.get("ema9") or 0) > float(features.get("ema20") or 0) > float(features.get("ema50") or 0)
    below = close < float(features.get("vwap") or close) and float(features.get("ema9") or 0) < float(features.get("ema20") or 0) < float(features.get("ema50") or 0)
    volume_ok = float(features.get("volume_ratio") or 0) >= 0.8
    broke_up = close > float(features.get("orb_high") or close)
    broke_down = close < float(features.get("orb_low") or close)
    if atr_ratio >= float(config.get("expansion_atr_ratio") or 1.35):
        return {"regime": REGIME_VOL_EXPANSION, "reason": "ATR expansion", "features": features}
    if adx_v < float(config.get("adx_sideways") or 18) and atr_pct <= float(config.get("tight_range_atr_pct") or 0.15):
        return {"regime": REGIME_TIGHT_RANGE, "reason": "tight range and low ADX", "features": features}
    if adx_v >= float(config.get("adx_strong") or 22) and above and rsi_v >= float(config.get("rsi_bull") or 55) and volume_ok and broke_up:
        return {"regime": REGIME_STRONG_BULLISH, "reason": "VWAP EMA stack, ADX, volume, ORB up", "features": features}
    if adx_v >= float(config.get("adx_strong") or 22) and below and rsi_v <= float(config.get("rsi_bear") or 45) and volume_ok and broke_down:
        return {"regime": REGIME_STRONG_BEARISH, "reason": "VWAP EMA stack, ADX, volume, ORB down", "features": features}
    if adx_v < float(config.get("adx_sideways") or 18):
        return {"regime": REGIME_SIDEWAYS, "reason": "low ADX range", "features": features}
    if atr_ratio < 0.85:
        return {"regime": REGIME_VOL_CONTRACTION, "reason": "ATR contracting", "features": features}
    return {"regime": REGIME_UNCERTAIN, "reason": "filters do not agree", "features": features}
