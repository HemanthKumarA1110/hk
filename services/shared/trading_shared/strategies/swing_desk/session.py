"""Daily-bar helpers, costs, and indicator enrichment for swing desk."""

from __future__ import annotations

import pandas as pd

from trading_shared.strategies.ta import ema, rsi, sma

BROKERAGE_PCT = 0.0003
SLIPPAGE_PCT = 0.0002
STT_SELL_PCT = 0.001  # 0.1% on sell side (delivery equity)
EXCHANGE_PCT = 0.0000345  # NSE equity txn charge (approx, both legs)
SEBI_PCT = 0.000001  # SEBI turnover fee
STAMP_BUY_PCT = 0.00015  # 0.015% stamp duty on buy notional
GST_RATE = 0.18  # GST on brokerage + exchange charges

WARMUP_BARS = 210
WARMUP_CALENDAR_DAYS = 320  # ~210 trading days + holidays buffer


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = df["high"]
    low = df["low"]
    close = df["close"]
    prev_close = close.shift(1)
    tr = pd.concat(
        [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return tr.rolling(period, min_periods=1).mean()


def enrich_swing_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    if "timestamp" not in out.columns:
        out["timestamp"] = pd.RangeIndex(len(out))
    out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True, format="mixed", errors="coerce")
    out["ema20"] = ema(out["close"], 20)
    out["ema50"] = ema(out["close"], 50)
    out["ema200"] = ema(out["close"], 200)
    out["rsi14"] = rsi(out["close"], 14)
    out["vol_avg20"] = out["volume"].rolling(20, min_periods=1).mean()
    out["atr14"] = atr(out, 14)
    out["high_close_20"] = out["close"].shift(1).rolling(20, min_periods=20).max()
    return out


def bar_date(ts) -> object:
    if hasattr(ts, "date"):
        return ts.date()
    return pd.to_datetime(ts, utc=True, format="mixed", errors="coerce").date()


def _leg_statutory(notional: float, *, is_buy: bool) -> float:
    brokerage = notional * BROKERAGE_PCT
    slippage = notional * SLIPPAGE_PCT
    exchange = notional * EXCHANGE_PCT
    sebi = notional * SEBI_PCT
    gst = (brokerage + exchange) * GST_RATE
    stamp = notional * STAMP_BUY_PCT if is_buy else 0.0
    stt = notional * STT_SELL_PCT if not is_buy else 0.0
    return brokerage + slippage + exchange + sebi + gst + stamp + stt


def swing_entry_cost(entry_price: float, qty: int) -> float:
    return _leg_statutory(entry_price * qty, is_buy=True)


def swing_exit_cost(exit_price: float, qty: int) -> float:
    return _leg_statutory(exit_price * qty, is_buy=False)


def swing_transaction_cost(entry_price: float, exit_price: float, qty: int) -> float:
    return swing_entry_cost(entry_price, qty) + swing_exit_cost(exit_price, qty)


def swing_low(df: pd.DataFrame, idx: int, lookback: int = 5) -> float:
    start = max(0, idx - lookback + 1)
    return float(df["low"].iloc[start : idx + 1].min())


def swing_high(df: pd.DataFrame, idx: int, lookback: int = 5) -> float:
    start = max(0, idx - lookback + 1)
    return float(df["high"].iloc[start : idx + 1].max())


def position_qty(equity: float, entry: float, stoploss: float, risk_pct: float = 0.75) -> int:
    """Risk-based sizing; returns 0 if stop invalid (caller may fall back)."""
    from trading_shared.strategies.swing_desk.sizing import volatility_position_qty

    return volatility_position_qty(equity, entry, stoploss, risk_pct=risk_pct)


def position_notional(qty: int, price: float) -> float:
    return qty * price
