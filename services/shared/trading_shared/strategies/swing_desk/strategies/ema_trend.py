"""20/50 EMA crossover trend-following (long-only, filtered)."""

from __future__ import annotations

import pandas as pd

from trading_shared.strategies.swing_desk.exits import layered_exit_check, update_trailing_layers
from trading_shared.strategies.swing_desk.session import swing_low
from trading_shared.strategies.swing_desk.sizing import atr_stop
from trading_shared.strategies.swing_desk.strategies.base import SwingSignal, SwingStrategy

# Tunables (promoted from 1y Angel OFAT — see scripts/refine_swing_wr_pnl.py)
MIN_EMA_SEP_PCT = 0.15
VOL_MULT = 1.05
TRAIL_PCT = 5.5
ATR_STOP_MULT = 2.0
MAX_EXTENSION_ATR = 2.5
TARGET_R = 2.5


class EmaTrendStrategy(SwingStrategy):
    id = "ema_trend"
    code = "SWING-EMA"
    max_hold_days = 45
    min_ema_sep_pct = MIN_EMA_SEP_PCT
    vol_mult = VOL_MULT
    trail_pct = TRAIL_PCT
    atr_stop_mult = ATR_STOP_MULT
    max_extension_atr = MAX_EXTENSION_ATR
    target_r = TARGET_R

    def try_entry(self, df: pd.DataFrame, idx: int, in_position: bool) -> SwingSignal | None:
        if in_position or idx < 210:
            return None
        row = df.iloc[idx]
        prev = df.iloc[idx - 1]
        close = float(row["close"])
        ema20 = float(row["ema20"])
        ema50 = float(row["ema50"])
        ema200 = float(row.get("ema200") or close)
        prev_ema20 = float(prev["ema20"])
        prev_ema50 = float(prev["ema50"])
        atr_val = float(row.get("atr14") or 0)

        if close <= ema200 or ema50 < ema200 * 0.995:
            return None
        if ema20 <= prev_ema20:
            return None
        if atr_val <= 0:
            return None

        if (close - ema20) / atr_val > float(self.max_extension_atr):
            return None

        sep_pct = (ema20 - ema50) / close * 100 if close else 0
        if sep_pct < float(self.min_ema_sep_pct):
            return None

        vol = float(row["volume"])
        vol_avg = float(row.get("vol_avg20") or vol)
        if vol <= vol_avg * float(self.vol_mult):
            return None

        if prev_ema20 <= prev_ema50 and ema20 > ema50 and close > ema20 and close > ema50:
            structural = swing_low(df, idx, 10)
            stop = atr_stop(close, atr_val, mult=float(self.atr_stop_mult), floor_stop=structural)
            if stop >= close:
                return None
            return SwingSignal(
                entry=close,
                stoploss=stop,
                strategy_id=self.id,
                strategy_code=self.code,
                max_hold_days=self.max_hold_days,
                trailing_pct=float(self.trail_pct),
            )
        return None

    def try_exit(self, position: dict, df: pd.DataFrame, idx: int) -> tuple[float, str] | None:
        if idx < 1:
            return None
        row = df.iloc[idx]
        prev = df.iloc[idx - 1]
        update_trailing_layers(position, row)

        hit = layered_exit_check(position, df, idx, target_r=float(self.target_r))
        if hit:
            return hit

        if float(prev["ema20"]) >= float(prev["ema50"]) and float(row["ema20"]) < float(row["ema50"]):
            return float(row["close"]), "ema_cross"
        return None
