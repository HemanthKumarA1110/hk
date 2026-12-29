"""RSI mean-reversion with 200 EMA uptrend filter (long-only, momentum turn)."""

from __future__ import annotations

import pandas as pd

from trading_shared.strategies.swing_desk.exits import layered_exit_check, update_trailing_layers
from trading_shared.strategies.swing_desk.session import swing_low
from trading_shared.strategies.swing_desk.sizing import atr_stop
from trading_shared.strategies.swing_desk.strategies.base import SwingSignal, SwingStrategy

# Tunables (promoted from 1y Angel OFAT — see scripts/refine_swing_wr_pnl.py)
RSI_ENTRY = 35
RSI_EXIT = 58
ATR_STOP_MULT = 2.0
VOL_MULT = 1.05
TARGET_R = 2.2
MAX_HOLD_DAYS = 15


class RsiMeanReversionStrategy(SwingStrategy):
    id = "rsi_mean_reversion"
    code = "SWING-RSI"
    max_hold_days = MAX_HOLD_DAYS
    rsi_entry = RSI_ENTRY
    rsi_exit = RSI_EXIT
    atr_stop_mult = ATR_STOP_MULT
    vol_mult = VOL_MULT
    target_r = TARGET_R

    def try_entry(self, df: pd.DataFrame, idx: int, in_position: bool) -> SwingSignal | None:
        if in_position or idx < 210:
            return None
        row = df.iloc[idx]
        prev = df.iloc[idx - 1]
        close = float(row["close"])
        rsi_val = float(row["rsi14"])
        prev_rsi = float(prev["rsi14"])
        ema200 = float(row["ema200"])
        atr_val = float(row.get("atr14") or 0)

        if close <= ema200 * 1.005 or atr_val <= 0:
            return None
        if rsi_val >= float(self.rsi_entry) or rsi_val <= prev_rsi:
            return None

        vol = float(row["volume"])
        vol_avg = float(row.get("vol_avg20") or vol)
        if vol <= vol_avg * float(self.vol_mult):
            return None

        if ema200 > 0 and close < ema200 - 1.5 * atr_val:
            return None

        structural = swing_low(df, idx, 5)
        stop = atr_stop(close, atr_val, mult=float(self.atr_stop_mult), floor_stop=structural)
        if stop >= close:
            return None

        return SwingSignal(
            entry=close,
            stoploss=stop,
            strategy_id=self.id,
            strategy_code=self.code,
            max_hold_days=int(self.max_hold_days),
        )

    def try_exit(self, position: dict, df: pd.DataFrame, idx: int) -> tuple[float, str] | None:
        if idx < 1:
            return None
        row = df.iloc[idx]
        prev = df.iloc[idx - 1]
        update_trailing_layers(position, row)

        hit = layered_exit_check(position, df, idx, target_r=float(self.target_r), time_stop_fraction=0.8)
        if hit:
            return hit

        if float(prev["rsi14"]) <= float(self.rsi_exit) and float(row["rsi14"]) > float(self.rsi_exit):
            return float(row["close"]), "rsi_exit"
        return None
