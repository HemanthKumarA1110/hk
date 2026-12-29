"""Candidate quality score 0–100 with component breakdown."""

from __future__ import annotations

from typing import Any

import pandas as pd

from trading_shared.strategies.swing_desk.config import DEFAULT_RS_LOOKBACK, SCORE_WEIGHTS
from trading_shared.strategies.swing_desk.relative_strength import relative_strength
from trading_shared.strategies.swing_desk.session import WARMUP_BARS, enrich_swing_frame
from trading_shared.strategies.swing_desk.strategies import get_strategy


def score_candidate(
    df: pd.DataFrame,
    strategy_code: str,
    *,
    nifty_df: pd.DataFrame | None = None,
    rs_lookback: int = DEFAULT_RS_LOOKBACK,
    signal_present: bool = False,
) -> dict[str, Any]:
    """
    Return {"score": 0-100, "components": {...}, "rs": ...}.

    Components (weights in SCORE_WEIGHTS):
    - trend, relative_strength, momentum, volume, volatility, setup_quality
    """
    if df is None or len(df) < WARMUP_BARS:
        return {"score": 0.0, "components": {}, "rs": 0.0, "reason": "insufficient_bars"}

    enriched = enrich_swing_frame(df) if "ema200" not in df.columns else df
    row = enriched.iloc[-1]
    close = float(row["close"])
    ema20 = float(row.get("ema20") or close)
    ema50 = float(row.get("ema50") or close)
    ema200 = float(row.get("ema200") or close)
    atr = float(row.get("atr14") or 0)

    w_trend = SCORE_WEIGHTS["trend"]
    trend_pts = 0.0
    if close > ema200:
        trend_pts += w_trend * 0.4
    if ema50 > ema200:
        trend_pts += w_trend * 0.3
    if ema20 > ema50:
        trend_pts += w_trend * 0.3
    if ema200 > 0:
        dist = min(max((close / ema200 - 1) * 100, 0), 10) / 10
        trend_pts = min(w_trend, trend_pts + dist * w_trend * 0.15)

    rs_info = relative_strength(enriched, nifty_df, lookback=rs_lookback)
    rs = float(rs_info["rs"])
    w_rs = SCORE_WEIGHTS["relative_strength"]
    rs_pts = max(0.0, min(w_rs, (rs + 5) / 15 * w_rs))

    w_mom = SCORE_WEIGHTS["momentum"]
    rets = enriched["close"].pct_change().dropna()
    mom = float(rets.tail(min(20, len(rets))).sum()) * 100 if len(rets) else 0.0
    mom_pts = min(w_mom, mom / 8.0 * w_mom) if mom > 0 else 0.0

    w_vol = SCORE_WEIGHTS["volume"]
    vol = float(row.get("volume") or 0)
    vol_avg = float(row.get("vol_avg20") or vol or 1)
    rel_vol = vol / vol_avg if vol_avg else 1.0
    vol_pts = min(w_vol, max(0.0, (rel_vol - 0.8) / 1.2 * w_vol))

    w_atr = SCORE_WEIGHTS["volatility"]
    atr_pct = (atr / close * 100) if close else 0.0
    if 1.0 <= atr_pct <= 4.0:
        atr_pts = float(w_atr)
    elif 0.5 <= atr_pct < 1.0 or 4.0 < atr_pct <= 6.0:
        atr_pts = w_atr * 0.5
    else:
        atr_pts = w_atr * 0.15

    w_setup = SCORE_WEIGHTS["setup_quality"]
    setup_pts = 0.0
    setup_fresh = False
    try:
        strategy = get_strategy(strategy_code=strategy_code)
        idx = len(enriched) - 1
        has_signal = signal_present or bool(strategy.try_entry(enriched, idx, in_position=False))
        if has_signal:
            setup_fresh = True
            if idx >= 1 and not strategy.try_entry(enriched, idx - 1, in_position=False):
                setup_pts = float(w_setup)
            else:
                setup_pts = w_setup * 0.85
    except ValueError:
        pass

    components = {
        "trend": round(trend_pts, 2),
        "relative_strength": round(rs_pts, 2),
        "momentum": round(mom_pts, 2),
        "volume": round(vol_pts, 2),
        "volatility": round(atr_pts, 2),
        "setup_quality": round(setup_pts, 2),
    }
    score = max(0.0, min(100.0, round(sum(components.values()), 2)))

    return {
        "score": score,
        "components": components,
        "rs": rs,
        "rs_detail": rs_info,
        "atr_pct": round(atr_pct, 3),
        "rel_vol": round(rel_vol, 3),
        "setup_fresh": setup_fresh,
        "strategy_code": strategy_code,
    }


# Backward-compatible alias used by stock_picker / older callers
def score_swing_candidate(
    df: pd.DataFrame,
    strategy_code: str,
    *,
    nifty_df: pd.DataFrame | None = None,
) -> float:
    return float(score_candidate(df, strategy_code, nifty_df=nifty_df)["score"])
