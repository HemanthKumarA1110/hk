"""20-day breakout with volume confirmation and ATR chandelier trail (long-only)."""

from __future__ import annotations

import pandas as pd

from trading_shared.strategies.swing_desk.exits import layered_exit_check, update_trailing_layers
from trading_shared.strategies.swing_desk.sizing import atr_stop
from trading_shared.strategies.swing_desk.strategies.base import SwingSignal, SwingStrategy

# Tunables (promoted combo_pnl from 1y Angel OFAT — see scripts/refine_swing_wr_pnl.py)
VOL_MULT = 1.15
BREAKOUT_BUFFER_PCT = 0.1
CHANDELIER_MULT = 3.0
ATR_STOP_MULT = 2.25
MAX_CHASE_ATR = 2.0
TARGET_R = 3.0


class BreakoutAtrStrategy(SwingStrategy):
    id = "breakout_atr"
    code = "SWING-BO-ATR"
    max_hold_days = 45
    vol_mult = VOL_MULT
    breakout_buffer_pct = BREAKOUT_BUFFER_PCT
    chandelier_mult = CHANDELIER_MULT
    atr_stop_mult = ATR_STOP_MULT
    max_chase_atr = MAX_CHASE_ATR
    target_r = TARGET_R

    def try_entry(self, df: pd.DataFrame, idx: int, in_position: bool) -> SwingSignal | None:
        if in_position or idx < 210:
            return None
        row = df.iloc[idx]
        close = float(row["close"])
        ema200 = float(row.get("ema200") or close)
        if close <= ema200:
            return None

        prior_high = row.get("high_close_20")
        if prior_high is None or pd.isna(prior_high):
            return None
        prior_high = float(prior_high)
        buffer = close * (float(self.breakout_buffer_pct) / 100)

        vol = float(row["volume"])
        vol_avg = float(row.get("vol_avg20") or vol)
        atr_val = float(row.get("atr14") or 0)
        if close <= prior_high + buffer or vol <= vol_avg * float(self.vol_mult) or atr_val <= 0:
            return None

        ema20 = float(row.get("ema20") or close)
        ema50 = float(row.get("ema50") or close)
        if ema20 < ema50:
            return None

        if (close - prior_high) > float(self.max_chase_atr) * atr_val:
            return None

        stop = atr_stop(close, atr_val, mult=float(self.atr_stop_mult), floor_stop=prior_high - atr_val)
        if stop >= close:
            return None

        return SwingSignal(
            entry=close,
            stoploss=stop,
            strategy_id=self.id,
            strategy_code=self.code,
            max_hold_days=self.max_hold_days,
            use_chandelier=True,
            chandelier_atr_mult=float(self.chandelier_mult),
        )

    def try_exit(self, position: dict, df: pd.DataFrame, idx: int) -> tuple[float, str] | None:
        row = df.iloc[idx]
        update_trailing_layers(position, row)
        hit = layered_exit_check(position, df, idx, target_r=float(self.target_r))
        if hit:
            reason = hit[1]
            if reason == "hard_stop":
                return hit[0], "chandelier_stop"
            return hit
        return None
