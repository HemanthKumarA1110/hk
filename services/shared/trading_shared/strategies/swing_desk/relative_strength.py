"""Relative strength vs Nifty for swing candidate ranking."""

from __future__ import annotations

from typing import Any

import pandas as pd


def relative_strength(
    stock_df: pd.DataFrame,
    nifty_df: pd.DataFrame | None,
    *,
    lookback: int = 20,
) -> dict[str, Any]:
    """
    RS = stock return over lookback minus Nifty return over same lookback (pct points).
    Uses closes only; no lookahead.
    """
    empty = {"rs": 0.0, "stock_return": 0.0, "nifty_return": 0.0, "lookback": lookback}
    if stock_df is None or len(stock_df) < lookback + 1:
        return empty

    stock_close = stock_df["close"].astype(float)
    stock_ret = float(stock_close.iloc[-1] / stock_close.iloc[-lookback - 1] - 1) * 100

    nifty_ret = 0.0
    if nifty_df is not None and len(nifty_df) >= lookback + 1:
        nifty_close = nifty_df["close"].astype(float)
        nifty_ret = float(nifty_close.iloc[-1] / nifty_close.iloc[-lookback - 1] - 1) * 100

    rs = stock_ret - nifty_ret
    return {
        "rs": round(rs, 3),
        "stock_return": round(stock_ret, 3),
        "nifty_return": round(nifty_ret, 3),
        "lookback": lookback,
    }


def rs_passes(rs_info: dict[str, Any], min_rs: float) -> tuple[bool, str]:
    rs = float(rs_info.get("rs") or 0)
    if rs < float(min_rs):
        return False, f"rs_{rs:.2f}_below_min_{min_rs}"
    return True, ""
