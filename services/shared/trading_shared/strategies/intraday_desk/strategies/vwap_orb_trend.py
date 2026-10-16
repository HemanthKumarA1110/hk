"""VWAP + Opening Range breakout with EMA trend filter (INTRA-VWAP-ORB).

Class name: VwapOrbTrendFilter (prompt: VWAP_ORB_TrendFilter).
Matches the shared IntradayStrategy interface (try_entry / try_exit).
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

from trading_shared.strategies.intraday_desk import reject_codes as RC
from trading_shared.strategies.intraday_desk.intra_vwap_orb_tuning import (
    INTRA_VWAP_ORB_DEFAULTS,
    merge_intra_vwap_orb_params,
    minutes_to_time,
)
from trading_shared.strategies.intraday_desk.session import (
    bar_time,
    is_entry_window,
    is_force_exit_bar,
    trading_date,
)
from trading_shared.strategies.intraday_desk.strategies.base import IntradaySignal, IntradayStrategy

logger = logging.getLogger(__name__)

# Module-level aliases (tests / docs) — prefer INTRA_VWAP_ORB_DEFAULTS for live defaults.
EMA_FAST = int(INTRA_VWAP_ORB_DEFAULTS["ema_fast"])
EMA_SLOW = int(INTRA_VWAP_ORB_DEFAULTS["ema_slow"])
ATR_PERIOD = int(INTRA_VWAP_ORB_DEFAULTS["atr_period"])
VOL_LOOKBACK = int(INTRA_VWAP_ORB_DEFAULTS["vol_lookback"])
VOL_MULT = float(INTRA_VWAP_ORB_DEFAULTS["vol_mult"])
ATR_STOP_MULT = float(INTRA_VWAP_ORB_DEFAULTS["atr_stop_mult"])
BREAKEVEN_ATR_MULT = float(INTRA_VWAP_ORB_DEFAULTS["breakeven_atr_mult"])
SCALE_OUT_R = float(INTRA_VWAP_ORB_DEFAULTS["scale_out_r"])
RISK_PCT = float(INTRA_VWAP_ORB_DEFAULTS["risk_pct"])
MAX_TRADES_PER_DAY = int(INTRA_VWAP_ORB_DEFAULTS["max_trades_per_day"])
MAX_CONSEC_STOPS = int(INTRA_VWAP_ORB_DEFAULTS["max_consec_stops"])
OR_END = minutes_to_time(int(INTRA_VWAP_ORB_DEFAULTS["or_end_min"]))
ENTRY_START = minutes_to_time(int(INTRA_VWAP_ORB_DEFAULTS["entry_start_min"]))
ENTRY_END = minutes_to_time(int(INTRA_VWAP_ORB_DEFAULTS["entry_end_min"]))
FORCE_EXIT = minutes_to_time(int(INTRA_VWAP_ORB_DEFAULTS["force_exit_min"]))


class VwapOrbTrendFilter(IntradayStrategy):
    """5m VWAP + OR breakout with EMA trend filter and ATR risk."""

    id = "vwap_orb"
    code = "INTRA-VWAP-ORB"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        p = merge_intra_vwap_orb_params(params)
        self.params = p
        self.ema_fast = int(p["ema_fast"])
        self.ema_slow = int(p["ema_slow"])
        self.atr_period = int(p["atr_period"])
        self.vol_lookback = int(p["vol_lookback"])
        self.vol_mult = float(p["vol_mult"])
        self.atr_stop_mult = float(p.get("atr_stop_mult") or p.get("atr_multiplier") or 1.5)
        self.breakeven_atr_mult = float(p["breakeven_atr_mult"])
        self.scale_out_r = float(p.get("scale_out_r") or p.get("partial_exit_r") or 1.0)
        self.risk_pct = float(p["risk_pct"])
        self.max_trades_per_day = int(p["max_trades_per_day"])
        self.max_consec_stops = int(p["max_consec_stops"])
        self.long_only = bool(p.get("long_only", False))
        self.or_end = minutes_to_time(int(p["or_end_min"]))
        self.entry_start = minutes_to_time(int(p["entry_start_min"]))
        self.entry_end = minutes_to_time(int(p.get("latest_entry_time_min") or p["entry_end_min"]))
        self.force_exit = minutes_to_time(int(p["force_exit_min"]))
        self.trail_ema_period = int(p.get("trail_ema_period") or self.ema_fast)

        self._day = None
        self._consec_stops = 0
        self._entries_disabled = False
        self.last_reject_reason: str | None = None
        self.reject_log: list[dict[str, Any]] = []

    def _reject(self, reason: str, **ctx: Any) -> None:
        self.last_reject_reason = reason
        if bool(self.params.get("enable_reject_logging", True)):
            if len(self.reject_log) < 500:
                self.reject_log.append({"reason": reason, "strategy": self.code, **ctx})
            logger.debug("INTRA-VWAP-ORB reject %s %s", reason, ctx)

    def _roll_day(self, ts) -> None:
        day = trading_date(ts)
        if day != self._day:
            self._day = day
            self._consec_stops = 0
            self._entries_disabled = False

    def entry_signal(self, df: pd.DataFrame, idx: int, traded_today: bool = False) -> IntradaySignal | None:
        return self.try_entry(df, idx, traded_today)

    def exit_signal(
        self, position: dict, df: pd.DataFrame, idx: int
    ) -> tuple[float, str] | tuple[float, str, float] | None:
        return self.try_exit(position, df, idx)

    def stoploss_price(
        self,
        side: str,
        entry: float,
        atr: float,
        or_high: float,
        or_low: float,
    ) -> float:
        """Initial stop: ATR stop vs OR edge, whichever is tighter to entry."""
        mult = self.atr_stop_mult
        buffer = entry * (float(self.params.get("stop_buffer_pct") or 0.0) / 100)
        atr_stop = entry - mult * atr - buffer if side == "BUY" else entry + mult * atr + buffer
        if side == "BUY":
            or_stop = float(or_low) - buffer
            return max(atr_stop, or_stop) if or_stop < entry else atr_stop
        or_stop = float(or_high) + buffer
        return min(atr_stop, or_stop) if or_stop > entry else atr_stop

    def on_trade_closed(self, *, day, exit_reason: str) -> None:
        """Update circuit-breaker state after a position fully closes."""
        if day != self._day:
            self._day = day
            self._consec_stops = 0
            self._entries_disabled = False
        if str(exit_reason).startswith("stoploss") or exit_reason == "stop":
            self._consec_stops += 1
            if self._consec_stops >= self.max_consec_stops:
                self._entries_disabled = True
        else:
            self._consec_stops = 0

    def _ema_at(self, row: pd.Series, period: int, fallback: float) -> float:
        col = f"ema{period}"
        if col in row.index and not pd.isna(row.get(col)):
            return float(row.get(col))
        return fallback

    def try_entry(self, df: pd.DataFrame, idx: int, traded_today: bool) -> IntradaySignal | None:
        self.last_reject_reason = None
        need = max(self.ema_slow, self.vol_lookback, self.atr_period, self.trail_ema_period) + 1
        if idx < need:
            self._reject(RC.INSUFFICIENT_BARS, idx=idx)
            return None

        row = df.iloc[idx]
        ts = row["timestamp"]
        self._roll_day(ts)

        if is_force_exit_bar(ts, force_exit_time=self.force_exit):
            self._reject(RC.FORCE_EXIT_WINDOW, ts=str(ts))
            return None
        if not is_entry_window(ts, self.entry_start, self.entry_end):
            self._reject(RC.OUTSIDE_ENTRY_WINDOW, ts=str(ts))
            return None
        if bar_time(ts) < self.or_end:
            self._reject(RC.BEFORE_OR_END, ts=str(ts))
            return None
        if traded_today:
            self._reject(RC.MAX_TRADES_REACHED)
            return None
        if self._entries_disabled:
            self._reject(RC.ENTRIES_DISABLED)
            return None

        close = float(row["close"])
        atr = float(row.get("atr") or 0)
        if atr <= 0 or close <= 0:
            self._reject(RC.STOP_DISTANCE_INVALID, atr=atr)
            return None

        ema_fast = self._ema_at(row, self.ema_fast, 0.0)
        ema_slow = self._ema_at(row, self.ema_slow, 0.0)
        if ema_fast <= 0 or ema_slow <= 0:
            self._reject(RC.EMA_ALIGNMENT_FAILED)
            return None
        vwap = float(row.get("vwap") or close)
        or_high = row.get("or_high")
        or_low = row.get("or_low")
        if or_high is None or or_low is None or pd.isna(or_high) or pd.isna(or_low):
            self._reject(RC.INVALID_OR)
            return None
        or_high = float(or_high)
        or_low = float(or_low)
        if or_high <= or_low:
            self._reject(RC.INVALID_OR, or_high=or_high, or_low=or_low)
            return None

        if bool(self.params.get("enable_volatility_filter")):
            atr_pct = atr / close * 100
            min_atr = float(self.params.get("min_atr_pct") or 0.0)
            if min_atr > 0 and atr_pct < min_atr:
                self._reject(RC.VOLATILITY_FILTER_FAILED, atr_pct=round(atr_pct, 4))
                return None
            width_pct = (or_high - or_low) / close * 100
            min_w = float(self.params.get("min_or_width_pct") or 0.0)
            max_w = float(self.params.get("max_or_width_pct") or 0.0)
            if min_w > 0 and width_pct < min_w:
                self._reject(RC.OR_WIDTH_FILTER_FAILED, width_pct=round(width_pct, 4))
                return None
            if max_w > 0 and width_pct > max_w:
                self._reject(RC.OR_WIDTH_FILTER_FAILED, width_pct=round(width_pct, 4))
                return None

        vol = float(row["volume"])
        vol_col = f"vol_avg{self.vol_lookback}"
        vol_avg = float(row.get(vol_col) or row.get("vol_avg10") or row.get("vol_avg20") or vol)
        if vol <= vol_avg * self.vol_mult:
            self._reject(RC.VOLUME_FILTER_FAILED, vol=vol, vol_avg=vol_avg)
            return None

        buffer_pct = float(self.params.get("breakout_buffer_pct") or 0.0)
        buffer = close * (buffer_pct / 100)
        require_vwap = bool(self.params.get("require_vwap_filter", True))
        require_ema = bool(self.params.get("require_ema_alignment", True))

        if bool(self.params.get("require_confirmed_close", True)):
            long_ok = close > or_high + buffer
            short_ok = close < or_low - buffer
        else:
            long_ok = close > or_high
            short_ok = close < or_low

        if require_ema:
            long_ok = long_ok and close > ema_fast and close > ema_slow
            short_ok = short_ok and close < ema_fast and close < ema_slow
        if require_vwap:
            long_ok = long_ok and close > vwap
            short_ok = short_ok and close < vwap

        if bool(self.params.get("require_ema_slope")):
            lb = max(1, int(self.params.get("ema_slope_lookback") or 1))
            ref_idx = idx - lb
            if ref_idx < 0:
                self._reject(RC.EMA_SLOPE_FAILED)
                return None
            ref = df.iloc[ref_idx]
            prev_fast = self._ema_at(ref, self.ema_fast, ema_fast)
            prev_slow = self._ema_at(ref, self.ema_slow, ema_slow)
            long_ok = long_ok and ema_fast > prev_fast and ema_slow >= prev_slow
            short_ok = short_ok and ema_fast < prev_fast and ema_slow <= prev_slow

        sep_pct = float(self.params.get("min_ema_separation_pct") or 0.0)
        if sep_pct > 0:
            sep = abs(ema_fast - ema_slow) / max(close, 1) * 100
            if sep < sep_pct:
                self._reject(RC.EMA_SEPARATION_FAILED, sep_pct=round(sep, 4))
                return None

        side: str | None = None
        if long_ok:
            side = "BUY"
        elif not self.long_only and short_ok:
            side = "SELL"
        if side is None:
            broke = close > or_high + buffer or close < or_low - buffer
            if not broke:
                self._reject(RC.OR_BREAKOUT_FAILED, close=close, or_high=or_high, or_low=or_low)
            elif require_vwap and not (close > vwap or close < vwap):
                self._reject(RC.VWAP_FILTER_FAILED)
            else:
                self._reject(RC.EMA_ALIGNMENT_FAILED, close=close, ema_fast=ema_fast, ema_slow=ema_slow)
            return None

        stop = self.stoploss_price(side, close, atr, or_high, or_low)
        risk = abs(close - stop)
        if risk <= 0:
            self._reject(RC.STOP_DISTANCE_INVALID, stop=stop, entry=close)
            return None

        min_stop = close * (float(self.params.get("minimum_stop_pct") or 0.0) / 100)
        max_stop = close * (float(self.params.get("maximum_stop_pct") or 0.0) / 100)
        if min_stop > 0 and risk < min_stop:
            self._reject(RC.STOP_CLAMP_FAILED, risk=risk, min_stop=min_stop)
            return None
        if max_stop > 0 and risk > max_stop:
            self._reject(RC.STOP_CLAMP_FAILED, risk=risk, max_stop=max_stop)
            return None

        scale_r = self.scale_out_r
        if side == "BUY":
            target = round(close + scale_r * risk, 2)
        else:
            target = round(close - scale_r * risk, 2)

        context = {
            "timestamp": str(ts),
            "strategy": self.code,
            "direction": side,
            "or_high": or_high,
            "or_low": or_low,
            "entry": close,
            "ema_fast": ema_fast,
            "ema_slow": ema_slow,
            "vwap": vwap,
            "atr": atr,
            "stop": round(stop, 2),
            "stop_distance": round(risk, 4),
            "target": target,
            "buffer_pct": buffer_pct,
            "scale_out_r": scale_r,
            "trail_ema_period": self.trail_ema_period,
        }
        logger.info(
            "INTRA-VWAP-ORB accept ts=%s side=%s entry=%.2f stop=%.2f target=%.2f vwap=%.2f atr=%.2f",
            ts,
            side,
            close,
            stop,
            target,
            vwap,
            atr,
        )

        return IntradaySignal(
            side=side,
            entry=round(close, 2),
            stoploss=round(stop, 2),
            target=target,
            strategy_id=self.id,
            strategy_code=self.code,
            context=context,
        )

    def try_exit(
        self, position: dict, df: pd.DataFrame, idx: int
    ) -> tuple[float, str] | tuple[float, str, float] | None:
        row = df.iloc[idx]
        side = position["side"]
        entry = float(position["entry_price"])
        stop = float(position["stoploss"])
        initial_stop = float(position.get("initial_stoploss") or stop)
        risk = abs(entry - initial_stop)
        atr = float(row.get("atr") or 0)
        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
        trail_period = int(self.params.get("trail_ema_period") or self.ema_fast)
        trail_ema = self._ema_at(row, trail_period, self._ema_at(row, self.ema_fast, close))

        if side == "BUY":
            position["highest_price"] = max(float(position.get("highest_price") or entry), high)
            fav = close - entry
        else:
            position["lowest_price"] = min(float(position.get("lowest_price") or entry), low)
            fav = entry - close

        if bool(self.params.get("enable_breakeven", True)) and not position.get("breakeven_moved"):
            be_r = float(self.params.get("breakeven_trigger_r") or 0.0)
            be_buf = entry * (float(self.params.get("breakeven_buffer_pct") or 0.0) / 100)
            trigger_hit = False
            if be_r > 0 and risk > 0:
                trigger_hit = fav >= be_r * risk
            elif atr > 0:
                trigger_hit = fav >= self.breakeven_atr_mult * atr
            if trigger_hit:
                if side == "BUY":
                    position["stoploss"] = max(float(position["stoploss"]), entry + be_buf)
                else:
                    position["stoploss"] = min(float(position["stoploss"]), entry - be_buf)
                position["breakeven_moved"] = True
                stop = float(position["stoploss"])

        if side == "BUY" and low <= stop:
            return float(stop), "stoploss"
        if side == "SELL" and high >= stop:
            return float(stop), "stoploss"

        partial_enabled = bool(self.params.get("partial_exit_enabled", True))
        partial_pct = float(self.params.get("partial_exit_pct") or 0.5)
        partial_r = float(self.params.get("partial_exit_r") or self.scale_out_r)
        trail_act_r = float(self.params.get("trail_activation_r") or partial_r)

        scaled = bool(position.get("scaled_out"))
        if partial_enabled and not scaled and risk > 0 and fav >= partial_r * risk:
            return float(close), f"scale_out_{partial_r}R", max(0.01, min(partial_pct, 0.99))

        # Trail on completed close vs trail EMA after activation R / scale-out.
        if scaled or (not partial_enabled and risk > 0 and fav >= trail_act_r * risk):
            if side == "BUY" and close < trail_ema:
                return float(close), "trail_ema"
            if side == "SELL" and close > trail_ema:
                return float(close), "trail_ema"

        return None
