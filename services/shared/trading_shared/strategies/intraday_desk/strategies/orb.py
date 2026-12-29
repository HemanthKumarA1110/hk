"""Opening Range Breakout — first-bar breakout with configurable risk filters."""

from __future__ import annotations

import logging
from datetime import time
from typing import Any

import pandas as pd

from trading_shared.strategies.intraday_desk import reject_codes as RC
from trading_shared.strategies.intraday_desk.intra_orb_tuning import (
    INTRA_ORB_DEFAULTS,
    merge_intra_orb_params,
    minutes_to_time,
    normalize_stop_mode,
)
from trading_shared.strategies.intraday_desk.strategies.base import IntradaySignal, IntradayStrategy
from trading_shared.strategies.intraday_desk.session import bar_time, is_entry_window, is_force_exit_bar

logger = logging.getLogger(__name__)

# Legacy module-level aliases (tests / imports).
ORB_ENTRY_END = time(11, 30)
MIN_OR_WIDTH_PCT = float(INTRA_ORB_DEFAULTS["min_or_width_pct"])
MAX_OR_WIDTH_PCT = float(INTRA_ORB_DEFAULTS["max_or_width_pct"])
MIN_RR = float(INTRA_ORB_DEFAULTS["min_rr"])
VOL_MULT = float(INTRA_ORB_DEFAULTS["vol_mult"])
BREAKOUT_BUFFER_PCT = float(INTRA_ORB_DEFAULTS["breakout_buffer_pct"])


class OpeningRangeBreakout(IntradayStrategy):
    id = "orb"
    code = "INTRA-ORB"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        self.params = merge_intra_orb_params(params)
        self.max_trades_per_day = int(self.params.get("max_trades_per_day") or 1)
        self.last_reject_reason: str | None = None
        self.reject_log: list[dict[str, Any]] = []

    def _reject(self, reason: str, **ctx: Any) -> None:
        self.last_reject_reason = reason
        if bool(self.params.get("enable_reject_logging", True)):
            if len(self.reject_log) < 500:
                entry = {"reason": reason, "strategy": self.code, **ctx}
                self.reject_log.append(entry)
            logger.debug("INTRA-ORB reject %s %s", reason, ctx)

    def try_entry(self, df: pd.DataFrame, idx: int, traded_today: bool) -> IntradaySignal | None:
        self.last_reject_reason = None
        if traded_today:
            self._reject(RC.MAX_TRADES_REACHED, idx=idx)
            return None
        if idx < 1:
            self._reject(RC.INSUFFICIENT_BARS, idx=idx)
            return None

        p = self.params
        row = df.iloc[idx]
        prev = df.iloc[idx - 1]
        ts = row["timestamp"]

        force_exit = minutes_to_time(int(p["force_exit_min"]))
        if is_force_exit_bar(ts, force_exit_time=force_exit):
            self._reject(RC.FORCE_EXIT_WINDOW, ts=str(ts))
            return None

        or_end = minutes_to_time(int(p["or_end_min"]))
        entry_start = minutes_to_time(int(p["entry_start_min"]))
        entry_end = minutes_to_time(int(p.get("latest_entry_time_min") or p["entry_end_min"]))
        t = bar_time(ts)
        if t < or_end:
            self._reject(RC.BEFORE_OR_END, ts=str(ts))
            return None
        if not is_entry_window(ts, entry_start, entry_end):
            self._reject(RC.OUTSIDE_ENTRY_WINDOW, ts=str(ts))
            return None

        or_high = row.get("or_high")
        or_low = row.get("or_low")
        if or_high is None or or_low is None or pd.isna(or_high) or pd.isna(or_low):
            self._reject(RC.INVALID_OR, ts=str(ts))
            return None

        or_high = float(or_high)
        or_low = float(or_low)
        if or_high <= or_low:
            self._reject(RC.INVALID_OR, or_high=or_high, or_low=or_low)
            return None

        close = float(row["close"])
        open_px = float(row["open"])
        high = float(row["high"])
        low = float(row["low"])
        prev_close = float(prev["close"])
        prev_high = float(prev["high"])
        prev_low = float(prev["low"])
        width = or_high - or_low
        width_pct = width / close * 100 if close else 0
        min_w = float(p["min_or_width_pct"])
        max_w = float(p["max_or_width_pct"])
        if width_pct < min_w or width_pct > max_w:
            self._reject(RC.OR_WIDTH_FILTER_FAILED, width_pct=round(width_pct, 4))
            return None

        mode = str(p.get("first_breakout_mode") or "prev_close_inside")
        if mode == "prev_bar_inside":
            if not (or_low <= prev_low and prev_high <= or_high):
                self._reject(RC.ORB_FIRST_BREAKOUT_FAILED, mode=mode)
                return None
        elif mode == "prev_not_above":
            if prev_close > or_high:
                self._reject(RC.ORB_FIRST_BREAKOUT_FAILED, mode=mode)
                return None
        else:
            if not (or_low <= prev_close <= or_high):
                self._reject(RC.ORB_FIRST_BREAKOUT_FAILED, mode=mode)
                return None

        vol = float(row["volume"])
        lookback = int(p.get("vol_lookback") or 20)
        vol_avg_col = f"vol_avg{lookback}"
        if vol_avg_col in row.index and not pd.isna(row.get(vol_avg_col)):
            vol_avg = float(row.get(vol_avg_col))
        elif "vol_avg20" in row.index and not pd.isna(row.get("vol_avg20")):
            vol_avg = float(row.get("vol_avg20") or vol)
        else:
            start = max(0, idx - lookback + 1)
            vol_avg = float(df["volume"].iloc[start : idx + 1].mean())
        if vol <= vol_avg * float(p["vol_mult"]):
            self._reject(RC.VOLUME_FILTER_FAILED, vol=vol, vol_avg=vol_avg)
            return None
        if bool(p.get("require_vol_rising")) and not bool(row.get("vol_rising", True)):
            self._reject(RC.VOLUME_FILTER_FAILED, rising=False)
            return None

        ema_period = int(p.get("ema_period") or 34)
        ema_col = f"ema{ema_period}"
        if ema_col in row.index and not pd.isna(row.get(ema_col)):
            ema_val = float(row.get(ema_col))
        elif "ema_trend" in row.index and not pd.isna(row.get("ema_trend")):
            ema_val = float(row.get("ema_trend"))
        else:
            ema_val = float(row.get("ema21") or close)

        if close <= open_px:
            self._reject(RC.BULLISH_CANDLE_FAILED, close=close, open=open_px)
            return None

        if bool(p.get("require_price_above_ema34", True)) and close <= ema_val:
            self._reject(RC.EMA34_FILTER_FAILED, close=close, ema=ema_val)
            return None

        if bool(p.get("require_ema34_slope_positive") or p.get("ema_slope")):
            lookback_bars = max(1, int(p.get("ema_slope_lookback") or 1))
            ref_idx = idx - lookback_bars
            if ref_idx < 0:
                self._reject(RC.EMA34_SLOPE_FAILED, lookback=lookback_bars)
                return None
            ref = df.iloc[ref_idx]
            prev_ema = None
            if ema_col in ref.index and not pd.isna(ref.get(ema_col)):
                prev_ema = float(ref.get(ema_col))
            elif "ema_trend" in ref.index and not pd.isna(ref.get("ema_trend")):
                prev_ema = float(ref.get("ema_trend"))
            elif "ema21" in ref.index:
                prev_ema = float(ref.get("ema21") or ema_val)
            if prev_ema is not None and ema_val <= prev_ema:
                self._reject(RC.EMA34_SLOPE_FAILED, ema=ema_val, prev_ema=prev_ema)
                return None

        min_dist = float(p.get("ema_min_dist_pct") or 0.0)
        if min_dist > 0 and ((close - ema_val) / max(ema_val, 1) * 100) < min_dist:
            self._reject(RC.EMA_DISTANCE_FAILED, dist_pct=round((close - ema_val) / max(ema_val, 1) * 100, 4))
            return None

        buffer_pct = float(p["breakout_buffer_pct"])
        # Confirmed breakout: completed bar close above OR high with buffer.
        if bool(p.get("require_confirmed_close", True)):
            buffer = close * (buffer_pct / 100)
            if close <= or_high + buffer:
                self._reject(
                    RC.ORB_BREAKOUT_FAILED,
                    close=close,
                    or_high=or_high,
                    buffer_pct=buffer_pct,
                )
                return None
        elif close <= or_high:
            self._reject(RC.ORB_BREAKOUT_FAILED, close=close, or_high=or_high)
            return None

        if bool(p.get("require_high_break")) and high <= or_high:
            self._reject(RC.ORB_BREAKOUT_FAILED, high=high, or_high=or_high)
            return None

        body_min = float(p.get("candle_body_min") or 0.0)
        if body_min > 0:
            rng = max(high - low, 0.01)
            body = abs(close - open_px)
            if body / rng < body_min:
                self._reject(RC.ORB_CANDLE_FILTER_FAILED, body_ratio=round(body / rng, 4))
                return None

        retest_mode = str(p.get("retest_mode") or "off")
        if retest_mode == "require":
            if idx < 2:
                self._reject(RC.ORB_RETEST_FAILED, idx=idx)
                return None
            earlier = df.iloc[idx - 2]
            if float(earlier["close"]) <= or_high:
                self._reject(RC.ORB_RETEST_FAILED)
                return None
            if float(row["low"]) > or_high:
                self._reject(RC.ORB_RETEST_FAILED)
                return None

        atr = float(row.get("atr") or close * 0.01)
        stop = self._compute_stop(close=close, or_high=or_high, or_low=or_low, atr=atr)
        if stop is None:
            return None

        risk = close - stop
        max_risk = close * (float(p.get("maximum_stop_pct") or p["max_risk_pct"]) / 100)
        min_risk = close * (float(p.get("minimum_stop_pct") or 0.0) / 100)
        if risk <= 0:
            self._reject(RC.STOP_DISTANCE_INVALID, stop=stop, entry=close)
            return None
        if risk > max_risk:
            self._reject(RC.STOP_CLAMP_FAILED, risk=risk, max_risk=max_risk)
            return None
        if min_risk > 0 and risk < min_risk:
            self._reject(RC.STOP_CLAMP_FAILED, risk=risk, min_risk=min_risk)
            return None

        target = round(close + float(p["min_rr"]) * risk, 2)
        trail = None
        if float(p.get("trail_after_r") or 0) > 0 and float(p.get("trail_atr_mult") or 0) > 0:
            trail = round(atr * float(p["trail_atr_mult"]) / max(close, 1) * 100, 4)

        context = {
            "timestamp": str(ts),
            "strategy": self.code,
            "direction": "BUY",
            "or_high": or_high,
            "or_low": or_low,
            "entry": close,
            "ema": ema_val,
            "ema_period": ema_period,
            "atr": atr,
            "stop": stop,
            "stop_distance": round(risk, 4),
            "stop_mode": p.get("stop_mode"),
            "target": target,
            "buffer_pct": buffer_pct,
            "min_rr": float(p["min_rr"]),
            "width_pct": round(width_pct, 4),
        }
        logger.info(
            "INTRA-ORB accept ts=%s entry=%.2f stop=%.2f target=%.2f or_h=%.2f ema=%.2f buf=%.3f%%",
            ts,
            close,
            stop,
            target,
            or_high,
            ema_val,
            buffer_pct,
        )

        return IntradaySignal(
            side="BUY",
            entry=close,
            stoploss=stop,
            target=target,
            trailing_pct=trail,
            strategy_id=self.id,
            strategy_code=self.code,
            context=context,
        )

    def _compute_stop(self, *, close: float, or_high: float, or_low: float, atr: float) -> float | None:
        p = self.params
        mode = normalize_stop_mode(p.get("stop_mode"), p.get("stop_method"))
        if mode == "OR_STRUCTURE":
            return round(or_low, 2)
        if mode == "OR_MID":
            return round((or_high + or_low) / 2, 2)
        if mode == "ATR":
            return round(close - atr * float(p.get("stop_atr_mult") or 1.0), 2)
        return round(close * (1 - float(p.get("stop_pct") or 0.2) / 100), 2)

    def try_exit(self, position: dict, df: pd.DataFrame, idx: int) -> tuple[float, str] | None:
        row = df.iloc[idx]
        side = position["side"]
        trail_after = float(self.params.get("trail_after_r") or 0)
        if trail_after > 0 and position.get("trailing_pct"):
            entry = float(position["entry_price"])
            stop0 = float(position.get("initial_stoploss") or position["stoploss"])
            risk = abs(entry - stop0)
            if risk > 0:
                fav = (float(row["close"]) - entry) if side == "BUY" else (entry - float(row["close"]))
                if fav >= trail_after * risk:
                    self.update_trailing(position, row)

        if side == "BUY":
            if row["low"] <= position["stoploss"]:
                return position["stoploss"], "stoploss"
            if row["high"] >= position["target"]:
                return position["target"], "target"
        else:
            if row["high"] >= position["stoploss"]:
                return position["stoploss"], "stoploss"
            if row["low"] <= position["target"]:
                return position["target"], "target"
        return None
