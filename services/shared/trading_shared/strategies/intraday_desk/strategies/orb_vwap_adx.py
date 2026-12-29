"""ORB + VWAP + EMA20/50 + ADX/RVOL intraday strategy (INTRA-ORB-VWAP-ADX).

Independent module — does not alter INTRA-ORB / INTRA-VWAP-ORB behavior.
Candle-close confirmation only; missing/stale indicators → NO TRADE.
"""

from __future__ import annotations

import logging
from datetime import time
from typing import Any

import pandas as pd

from trading_shared.strategies.intraday_desk import reject_codes as RC
from trading_shared.strategies.intraday_desk.intra_orb_vwap_adx_tuning import (
    INTRA_ORB_VWAP_ADX_DEFAULTS,
    merge_intra_orb_vwap_adx_params,
    minutes_to_time,
)
from trading_shared.strategies.intraday_desk.session import (
    bar_time,
    is_force_exit_bar,
    swing_high,
    swing_low,
    trading_date,
)
from trading_shared.strategies.intraday_desk.strategies.base import IntradaySignal, IntradayStrategy

logger = logging.getLogger(__name__)

EMA_FAST = int(INTRA_ORB_VWAP_ADX_DEFAULTS["ema_fast"])
EMA_SLOW = int(INTRA_ORB_VWAP_ADX_DEFAULTS["ema_slow"])
ADX_MIN = float(INTRA_ORB_VWAP_ADX_DEFAULTS["adx_min"])
RVOL_MIN = float(INTRA_ORB_VWAP_ADX_DEFAULTS["rvol_min"])
ATR_STOP_MULT = float(INTRA_ORB_VWAP_ADX_DEFAULTS["atr_stop_mult"])
MIN_SCORE = int(INTRA_ORB_VWAP_ADX_DEFAULTS["min_score"])
MAX_TRADES_PER_DAY = int(INTRA_ORB_VWAP_ADX_DEFAULTS["max_trades_per_day"])
FORCE_EXIT = minutes_to_time(int(INTRA_ORB_VWAP_ADX_DEFAULTS["force_exit_min"]))


class OrbVwapAdxFilter(IntradayStrategy):
    """Opening-range breakout with VWAP, EMA20/50, ADX, and RVOL filters."""

    id = "orb_vwap_adx"
    code = "INTRA-ORB-VWAP-ADX"

    def __init__(self, params: dict[str, Any] | None = None) -> None:
        p = merge_intra_orb_vwap_adx_params(params)
        self.params = p
        self.ema_fast = int(p["ema_fast"])
        self.ema_slow = int(p["ema_slow"])
        self.atr_period = int(p["atr_period"])
        self.vol_lookback = int(p["vol_lookback"])
        self.adx_min = float(p["adx_min"])
        self.rvol_min = float(p["rvol_min"])
        self.max_breakout_atr = float(p["max_breakout_atr"])
        self.min_body_ratio = float(p["min_body_ratio"])
        self.entry_mode = str(p["entry_mode"]).upper()
        self.min_score = float(p["min_score"])
        self.stop_mode = str(p["stop_mode"]).upper()
        self.atr_stop_mult = float(p["atr_stop_mult"])
        self.structure_lookback = int(p["structure_lookback"])
        self.risk_pct = float(p["risk_pct"])
        self.target_r = float(p["target_r"])
        self.max_trades_per_day = int(p["max_trades_per_day"])
        self.max_consec_losses = int(p["max_consec_losses"])
        self.max_daily_loss_pct = float(p["max_daily_loss_pct"])
        self.cooldown_minutes = int(p["cooldown_minutes"])
        self.long_only = bool(p.get("long_only", False))
        self.or_end = minutes_to_time(int(p["or_end_min"]))
        self.primary_start = minutes_to_time(int(p["primary_start_min"]))
        self.primary_end = minutes_to_time(int(p["primary_end_min"]))
        self.secondary_start = minutes_to_time(int(p["secondary_start_min"]))
        self.secondary_end = minutes_to_time(int(p["secondary_end_min"]))
        self.midday_start = minutes_to_time(int(p["midday_start_min"]))
        self.midday_end = minutes_to_time(int(p["midday_end_min"]))
        self.force_exit = minutes_to_time(int(p["force_exit_min"]))
        self.latest_entry = minutes_to_time(int(p["latest_entry_min"]))

        self._day = None
        self._consec_losses = 0
        self._daily_pnl_pct = 0.0
        self._entries_disabled = False
        self._cooldown_until: time | None = None
        self._trades_today = 0
        self._or_broke_high = False
        self._or_broke_low = False
        self._long_consumed = False
        self._short_consumed = False
        self.last_reject_reason: str | None = None
        self.reject_log: list[dict[str, Any]] = []

    def _reject(self, reason: str, **ctx: Any) -> None:
        self.last_reject_reason = reason
        if bool(self.params.get("enable_reject_logging", True)):
            if len(self.reject_log) < 500:
                self.reject_log.append({"reason": reason, "strategy": self.code, **ctx})
            logger.debug("INTRA-ORB-VWAP-ADX reject %s %s", reason, ctx)

    def _roll_day(self, ts) -> None:
        day = trading_date(ts)
        if day != self._day:
            self._day = day
            self._consec_losses = 0
            self._daily_pnl_pct = 0.0
            self._entries_disabled = False
            self._cooldown_until = None
            self._trades_today = 0
            self._or_broke_high = False
            self._or_broke_low = False
            self._long_consumed = False
            self._short_consumed = False

    def entry_signal(self, df: pd.DataFrame, idx: int, traded_today: bool = False) -> IntradaySignal | None:
        return self.try_entry(df, idx, traded_today)

    def exit_signal(
        self, position: dict, df: pd.DataFrame, idx: int
    ) -> tuple[float, str] | tuple[float, str, float] | None:
        return self.try_exit(position, df, idx)

    def _note_loss_cooldown(self, ts) -> None:
        t = bar_time(ts)
        mins = t.hour * 60 + t.minute + self.cooldown_minutes
        self._cooldown_until = minutes_to_time(mins)

    def _in_entry_windows(self, ts) -> tuple[bool, str]:
        t = bar_time(ts)
        if t > self.latest_entry:
            return False, "near_close"
        if bool(self.params.get("avoid_midday", True)) and self.midday_start <= t < self.midday_end:
            return False, "midday"
        if self.primary_start <= t <= self.primary_end:
            return True, "primary"
        if self.secondary_start <= t <= self.secondary_end:
            return True, "secondary"
        return False, "outside"

    def _ema_at(self, row: pd.Series, period: int) -> float | None:
        col = f"ema{period}"
        if col not in row.index or pd.isna(row.get(col)):
            return None
        val = float(row.get(col))
        return val if val > 0 else None

    def _rvol(self, row: pd.Series) -> float | None:
        if "volume_ratio" in row.index and not pd.isna(row.get("volume_ratio")):
            return float(row["volume_ratio"])
        vol = float(row.get("volume") or 0)
        vol_col = f"vol_avg{self.vol_lookback}"
        vol_avg = float(row.get(vol_col) or row.get("vol_avg20") or 0)
        if vol_avg <= 0 or vol <= 0:
            return None
        return vol / vol_avg

    def _candle_quality(self, row: pd.Series, side: str) -> tuple[bool, dict[str, float]]:
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        rng = max(h - l, 1e-9)
        body = abs(c - o)
        body_ratio = body / rng
        upper_wick = (h - max(o, c)) / rng
        lower_wick = (min(o, c) - l) / rng
        meta = {"body_ratio": round(body_ratio, 4), "upper_wick": round(upper_wick, 4), "lower_wick": round(lower_wick, 4)}
        if body_ratio < self.min_body_ratio:
            return False, meta
        if bool(self.params.get("require_wick_filter")):
            if side == "BUY" and upper_wick > float(self.params.get("max_upper_wick_ratio") or 0.35):
                return False, meta
            if side == "SELL" and lower_wick > float(self.params.get("max_lower_wick_ratio") or 0.35):
                return False, meta
        # Directional body
        if side == "BUY" and c <= o:
            return False, meta
        if side == "SELL" and c >= o:
            return False, meta
        return True, meta

    def detect_regime(self, row: pd.Series) -> str:
        close = float(row["close"])
        atr = float(row.get("atr") or 0)
        adx = float(row.get("adx14") or 0) if not pd.isna(row.get("adx14")) else 0.0
        ema_f = self._ema_at(row, self.ema_fast) or 0.0
        ema_s = self._ema_at(row, self.ema_slow) or 0.0
        atr_pct = (atr / close * 100) if close > 0 else 0.0
        min_atr = float(self.params.get("min_atr_pct") or 0.05)
        max_atr = float(self.params.get("max_atr_pct") or 2.5)
        if atr_pct >= max_atr * 0.85:
            return "high_vol"
        if atr_pct > 0 and atr_pct <= min_atr * 1.2:
            return "low_vol"
        if adx >= self.adx_min and ema_f > 0 and ema_s > 0:
            if ema_f > ema_s:
                return "trend_up"
            if ema_f < ema_s:
                return "trend_down"
        return "range"

    def score_signal(
        self,
        *,
        side: str,
        close: float,
        or_high: float,
        or_low: float,
        vwap: float,
        ema_f: float,
        ema_s: float,
        adx: float,
        rvol: float,
        body_ratio: float,
        window: str,
        atr: float,
        regime: str,
    ) -> tuple[float, dict[str, float]]:
        parts: dict[str, float] = {}
        # Breakout clarity (0–20)
        if side == "BUY":
            dist = (close - or_high) / max(atr, 1e-9)
        else:
            dist = (or_low - close) / max(atr, 1e-9)
        parts["breakout"] = float(max(0.0, min(20.0, 10.0 + dist * 10.0)))
        # VWAP (0–15)
        if side == "BUY":
            parts["vwap"] = 15.0 if close > vwap else 0.0
        else:
            parts["vwap"] = 15.0 if close < vwap else 0.0
        # EMA stack (0–15)
        if side == "BUY" and close > ema_f > ema_s:
            parts["ema"] = 15.0
        elif side == "SELL" and close < ema_f < ema_s:
            parts["ema"] = 15.0
        elif side == "BUY" and close > ema_f and close > ema_s:
            parts["ema"] = 10.0
        elif side == "SELL" and close < ema_f and close < ema_s:
            parts["ema"] = 10.0
        else:
            parts["ema"] = 0.0
        # ADX (0–15)
        parts["adx"] = float(max(0.0, min(15.0, (adx / max(self.adx_min, 1.0)) * 10.0)))
        # RVOL (0–15)
        parts["rvol"] = float(max(0.0, min(15.0, (rvol / max(self.rvol_min, 0.1)) * 10.0)))
        # Candle body (0–10)
        parts["body"] = float(max(0.0, min(10.0, body_ratio * 15.0)))
        # Time window (0–10)
        parts["time"] = 10.0 if window == "primary" else 5.0 if window == "secondary" else 0.0
        # Regime bonus (0–5 folded into score via clamp)
        if (side == "BUY" and regime in ("trend_up", "high_vol")) or (
            side == "SELL" and regime in ("trend_down", "high_vol")
        ):
            parts["regime"] = 5.0
        else:
            parts["regime"] = 0.0
        total = round(sum(parts.values()), 2)
        # Normalize to 0–100 (max raw ≈ 20+15+15+15+15+10+10+5 = 105)
        score = round(min(100.0, total * (100.0 / 105.0)), 2)
        return score, parts

    def stoploss_price(
        self,
        side: str,
        entry: float,
        atr: float,
        or_high: float,
        or_low: float,
        df: pd.DataFrame | None = None,
        idx: int | None = None,
    ) -> float:
        buffer = entry * (float(self.params.get("stop_buffer_pct") or 0.0) / 100)
        atr_stop = entry - self.atr_stop_mult * atr - buffer if side == "BUY" else entry + self.atr_stop_mult * atr + buffer
        struct_stop = None
        if df is not None and idx is not None:
            lb = self.structure_lookback
            if side == "BUY":
                struct_stop = swing_low(df, idx, lb) - buffer
            else:
                struct_stop = swing_high(df, idx, lb) + buffer
        # Also consider OR edge as structure
        or_stop = (float(or_low) - buffer) if side == "BUY" else (float(or_high) + buffer)

        mode = self.stop_mode
        if mode == "ATR":
            return atr_stop
        if mode == "STRUCTURE":
            candidates = [c for c in (struct_stop, or_stop) if c is not None]
            if not candidates:
                return atr_stop
            return max(candidates) if side == "BUY" else min(candidates)
        # HYBRID: tighter of ATR and structure/OR (closer to entry, still valid)
        candidates = [atr_stop]
        for c in (struct_stop, or_stop):
            if c is None:
                continue
            if side == "BUY" and c < entry:
                candidates.append(c)
            if side == "SELL" and c > entry:
                candidates.append(c)
        return max(candidates) if side == "BUY" else min(candidates)

    def _market_ok(self, row: pd.Series, side: str) -> bool:
        """Optional Nifty confirmation; missing columns → allow (fail-open)."""
        if not bool(self.params.get("market_confirmation")):
            return True
        mkt = row.get("mkt_close")
        mkt_ema = row.get("mkt_ema20")
        if mkt is None or mkt_ema is None or pd.isna(mkt) or pd.isna(mkt_ema):
            return True
        mkt_f, ema_f = float(mkt), float(mkt_ema)
        if side == "BUY":
            return mkt_f >= ema_f
        return mkt_f <= ema_f

    def _update_breakout_state(self, close: float, or_high: float, or_low: float, buffer: float) -> None:
        if close > or_high + buffer:
            self._or_broke_high = True
        if close < or_low - buffer:
            self._or_broke_low = True

    def _breakout_ok(self, close: float, or_high: float, or_low: float, buffer: float, side: str) -> bool:
        if side == "BUY":
            return close > or_high + buffer
        return close < or_low - buffer

    def _retest_ok(self, row: pd.Series, or_high: float, or_low: float, side: str) -> bool:
        low, high, close = float(row["low"]), float(row["high"]), float(row["close"])
        if side == "BUY":
            if not self._or_broke_high:
                return False
            # Touch OR high zone and close back above
            touched = low <= or_high * 1.001
            return touched and close > or_high
        if not self._or_broke_low:
            return False
        touched = high >= or_low * 0.999
        return touched and close < or_low

    def try_entry(self, df: pd.DataFrame, idx: int, traded_today: bool) -> IntradaySignal | None:
        self.last_reject_reason = None
        need = max(self.ema_slow, self.vol_lookback, self.atr_period, 20) + 1
        if idx < need:
            self._reject(RC.INSUFFICIENT_BARS, idx=idx)
            return None

        row = df.iloc[idx]
        ts = row["timestamp"]
        self._roll_day(ts)

        if is_force_exit_bar(ts, force_exit_time=self.force_exit):
            self._reject(RC.FORCE_EXIT_WINDOW, ts=str(ts))
            return None

        in_window, window = self._in_entry_windows(ts)
        if not in_window:
            self._reject(RC.OUTSIDE_ENTRY_WINDOW, ts=str(ts), window=window)
            return None
        if bar_time(ts) < self.or_end:
            self._reject(RC.BEFORE_OR_END, ts=str(ts))
            return None

        # traded_today from BT means at daily cap for max_trades_per_day
        if traded_today or self._trades_today >= self.max_trades_per_day:
            self._reject(RC.MAX_TRADES_REACHED, trades=self._trades_today)
            return None
        if self._entries_disabled:
            self._reject(RC.ENTRIES_DISABLED, daily_pnl_pct=self._daily_pnl_pct, consec=self._consec_losses)
            return None
        if self._cooldown_until is not None and bar_time(ts) < self._cooldown_until:
            self._reject(RC.COOLDOWN_ACTIVE, until=str(self._cooldown_until))
            return None

        close = float(row["close"])
        atr = float(row.get("atr") or 0)
        if atr <= 0 or close <= 0 or pd.isna(row.get("atr")):
            self._reject(RC.MISSING_DATA, field="atr")
            return None

        ema_f = self._ema_at(row, self.ema_fast)
        ema_s = self._ema_at(row, self.ema_slow)
        if ema_f is None or ema_s is None:
            self._reject(RC.MISSING_DATA, field="ema")
            return None

        vwap_raw = row.get("vwap")
        if vwap_raw is None or pd.isna(vwap_raw):
            self._reject(RC.MISSING_DATA, field="vwap")
            return None
        vwap = float(vwap_raw)

        adx_raw = row.get("adx14")
        if adx_raw is None or pd.isna(adx_raw):
            self._reject(RC.MISSING_DATA, field="adx")
            return None
        adx = float(adx_raw)

        rvol = self._rvol(row)
        if rvol is None:
            self._reject(RC.MISSING_DATA, field="rvol")
            return None

        or_high = row.get("or_high")
        or_low = row.get("or_low")
        if or_high is None or or_low is None or pd.isna(or_high) or pd.isna(or_low):
            self._reject(RC.INVALID_OR)
            return None
        or_high, or_low = float(or_high), float(or_low)
        if or_high <= or_low:
            self._reject(RC.INVALID_OR, or_high=or_high, or_low=or_low)
            return None

        atr_pct = atr / close * 100
        min_atr = float(self.params.get("min_atr_pct") or 0.0)
        max_atr = float(self.params.get("max_atr_pct") or 0.0)
        if min_atr > 0 and atr_pct < min_atr:
            self._reject(RC.VOLATILITY_FILTER_FAILED, atr_pct=round(atr_pct, 4))
            return None
        if max_atr > 0 and atr_pct > max_atr:
            self._reject(RC.VOLATILITY_FILTER_FAILED, atr_pct=round(atr_pct, 4))
            return None

        buffer_pct = float(self.params.get("breakout_buffer_pct") or 0.0)
        buffer = close * (buffer_pct / 100)
        self._update_breakout_state(close, or_high, or_low, buffer)

        regime = self.detect_regime(row)
        if bool(self.params.get("require_regime_filter", True)):
            if regime == "range" and not bool(self.params.get("allow_range_regime")):
                self._reject(RC.REGIME_FILTER_FAILED, regime=regime)
                return None
            if regime == "low_vol" and not bool(self.params.get("allow_low_vol_regime")):
                self._reject(RC.REGIME_FILTER_FAILED, regime=regime)
                return None
            if regime == "high_vol" and not bool(self.params.get("allow_high_vol_regime", True)):
                self._reject(RC.REGIME_FILTER_FAILED, regime=regime)
                return None

        if bool(self.params.get("require_adx", True)) and adx < self.adx_min:
            self._reject(RC.ADX_FILTER_FAILED, adx=adx)
            return None
        if bool(self.params.get("require_rvol", True)) and rvol < self.rvol_min:
            self._reject(RC.RVOL_FILTER_FAILED, rvol=round(rvol, 4))
            return None

        # Candidate sides from regime when filter on
        long_allowed = regime in ("trend_up", "high_vol", "range") if bool(self.params.get("allow_range_regime")) else regime in ("trend_up", "high_vol")
        short_allowed = regime in ("trend_down", "high_vol", "range") if bool(self.params.get("allow_range_regime")) else regime in ("trend_down", "high_vol")
        if not bool(self.params.get("require_regime_filter", True)):
            long_allowed = short_allowed = True

        mode = self.entry_mode
        long_break = self._breakout_ok(close, or_high, or_low, buffer, "BUY")
        short_break = self._breakout_ok(close, or_high, or_low, buffer, "SELL")
        long_retest = self._retest_ok(row, or_high, or_low, "BUY")
        short_retest = self._retest_ok(row, or_high, or_low, "SELL")

        long_entry = False
        short_entry = False
        entry_style = None
        if mode == "BREAKOUT":
            long_entry, short_entry = long_break, short_break
            entry_style = "BREAKOUT" if (long_break or short_break) else None
        elif mode == "RETEST":
            long_entry, short_entry = long_retest, short_retest
            entry_style = "RETEST" if (long_retest or short_retest) else None
        else:  # HYBRID
            if long_break or short_break:
                long_entry, short_entry = long_break, short_break
                entry_style = "BREAKOUT"
            elif long_retest or short_retest:
                long_entry, short_entry = long_retest, short_retest
                entry_style = "RETEST"

        if not long_entry and not short_entry:
            self._reject(RC.OR_BREAKOUT_FAILED, mode=mode, close=close, or_high=or_high, or_low=or_low)
            return None

        # Chase cap: do not buy extended breakouts
        if long_entry and (close - or_high) > self.max_breakout_atr * atr:
            self._reject(RC.BREAKOUT_CHASE_FAILED, dist_atr=round((close - or_high) / atr, 4))
            return None
        if short_entry and (or_low - close) > self.max_breakout_atr * atr:
            self._reject(RC.BREAKOUT_CHASE_FAILED, dist_atr=round((or_low - close) / atr, 4))
            return None

        if bool(self.params.get("require_vwap", True)):
            if long_entry and close <= vwap:
                long_entry = False
            if short_entry and close >= vwap:
                short_entry = False
            if not long_entry and not short_entry:
                self._reject(RC.VWAP_FILTER_FAILED, close=close, vwap=vwap)
                return None

        if bool(self.params.get("require_ema_alignment", True)):
            if long_entry and not (close > ema_f and close > ema_s):
                long_entry = False
            if short_entry and not (close < ema_f and close < ema_s):
                short_entry = False
            if not long_entry and not short_entry:
                self._reject(RC.EMA_ALIGNMENT_FAILED, close=close, ema_fast=ema_f, ema_slow=ema_s)
                return None

        side: str | None = None
        if long_entry and long_allowed and not self._long_consumed:
            side = "BUY"
        elif not self.long_only and short_entry and short_allowed and not self._short_consumed:
            side = "SELL"
        if side is None:
            if self._long_consumed or self._short_consumed:
                self._reject(RC.DUPLICATE_SIGNAL, long=self._long_consumed, short=self._short_consumed)
            else:
                self._reject(RC.REGIME_FILTER_FAILED, regime=regime, long_entry=long_entry, short_entry=short_entry)
            return None

        if not self._market_ok(row, side):
            self._reject(RC.MARKET_CONFIRM_FAILED, side=side)
            return None

        ok_candle, candle_meta = self._candle_quality(row, side)
        if not ok_candle:
            self._reject(RC.CANDLE_QUALITY_FAILED, **candle_meta)
            return None

        score, score_parts = self.score_signal(
            side=side,
            close=close,
            or_high=or_high,
            or_low=or_low,
            vwap=vwap,
            ema_f=ema_f,
            ema_s=ema_s,
            adx=adx,
            rvol=rvol,
            body_ratio=float(candle_meta["body_ratio"]),
            window=window,
            atr=atr,
            regime=regime,
        )
        if score < self.min_score:
            self._reject(RC.SCORE_FILTER_FAILED, score=score, min_score=self.min_score, parts=score_parts)
            return None

        stop = self.stoploss_price(side, close, atr, or_high, or_low, df=df, idx=idx)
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

        if side == "BUY":
            target = round(close + self.target_r * risk, 2)
        else:
            target = round(close - self.target_r * risk, 2)

        # Duplicate / consume breakout direction for the day
        if side == "BUY":
            self._long_consumed = True
        else:
            self._short_consumed = True
        self._trades_today += 1

        context = {
            "timestamp": str(ts),
            "strategy": self.code,
            "direction": side,
            "entry_style": entry_style,
            "or_high": or_high,
            "or_low": or_low,
            "entry": close,
            "ema_fast": ema_f,
            "ema_slow": ema_s,
            "vwap": vwap,
            "atr": atr,
            "adx": adx,
            "rvol": round(rvol, 4),
            "regime": regime,
            "window": window,
            "score": score,
            "score_parts": score_parts,
            "candle": candle_meta,
            "stop": round(stop, 2),
            "stop_distance": round(risk, 4),
            "target": target,
            "target_r": self.target_r,
            "stop_mode": self.stop_mode,
        }
        logger.info(
            "INTRA-ORB-VWAP-ADX accept ts=%s side=%s style=%s entry=%.2f stop=%.2f target=%.2f "
            "score=%.1f adx=%.1f rvol=%.2f regime=%s window=%s parts=%s",
            ts,
            side,
            entry_style,
            close,
            stop,
            target,
            score,
            adx,
            rvol,
            regime,
            window,
            score_parts,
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
        ts = row["timestamp"]
        side = position["side"]
        entry = float(position["entry_price"])
        stop = float(position["stoploss"])
        initial_stop = float(position.get("initial_stoploss") or stop)
        risk = abs(entry - initial_stop)
        atr = float(row.get("atr") or 0)
        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
        target = position.get("target")

        if side == "BUY":
            position["highest_price"] = max(float(position.get("highest_price") or entry), high)
            fav = close - entry
        else:
            position["lowest_price"] = min(float(position.get("lowest_price") or entry), low)
            fav = entry - close

        # Breakeven at 1R
        if bool(self.params.get("enable_breakeven", True)) and not position.get("breakeven_moved"):
            be_r = float(self.params.get("breakeven_trigger_r") or 1.0)
            be_buf = entry * (float(self.params.get("breakeven_buffer_pct") or 0.0) / 100)
            if risk > 0 and fav >= be_r * risk:
                if side == "BUY":
                    position["stoploss"] = max(float(position["stoploss"]), entry + be_buf)
                else:
                    position["stoploss"] = min(float(position["stoploss"]), entry - be_buf)
                position["breakeven_moved"] = True
                stop = float(position["stoploss"])

        # ATR trail after activation
        trail_act = float(self.params.get("trail_activation_r") or 1.0)
        trail_mult = float(self.params.get("trail_atr_mult") or 1.5)
        if atr > 0 and risk > 0 and fav >= trail_act * risk:
            if side == "BUY":
                trail = close - trail_mult * atr
                position["stoploss"] = max(float(position["stoploss"]), trail)
            else:
                trail = close + trail_mult * atr
                position["stoploss"] = min(float(position["stoploss"]), trail)
            stop = float(position["stoploss"])

        if side == "BUY" and low <= stop:
            return float(stop), "stoploss"
        if side == "SELL" and high >= stop:
            return float(stop), "stoploss"

        if target is not None:
            tgt = float(target)
            if side == "BUY" and high >= tgt:
                return tgt, "target"
            if side == "SELL" and low <= tgt:
                return tgt, "target"

        partial_enabled = bool(self.params.get("partial_exit_enabled", True))
        partial_pct = float(self.params.get("partial_exit_pct") or 0.5)
        partial_r = float(self.params.get("partial_exit_r") or 1.0)
        if partial_enabled and not position.get("scaled_out") and risk > 0 and fav >= partial_r * risk:
            return float(close), f"scale_out_{partial_r}R", max(0.01, min(partial_pct, 0.99))

        return None

    def on_trade_closed(
        self,
        *,
        day,
        exit_reason: str,
        pnl: float | None = None,
        r_multiple: float | None = None,
        ts=None,
    ) -> None:
        if day != self._day:
            self._day = day
            self._consec_losses = 0
            self._daily_pnl_pct = 0.0
            self._entries_disabled = False
            self._cooldown_until = None
            self._trades_today = 0
            self._or_broke_high = False
            self._or_broke_low = False
            self._long_consumed = False
            self._short_consumed = False

        is_loss = str(exit_reason).startswith("stoploss") or exit_reason == "stop"
        if r_multiple is not None:
            self._daily_pnl_pct += float(r_multiple) * self.risk_pct
            if float(r_multiple) < 0:
                is_loss = True
        elif pnl is not None and pnl < 0:
            is_loss = True

        if is_loss:
            self._consec_losses += 1
            if ts is not None:
                self._note_loss_cooldown(ts)
            if self._consec_losses >= self.max_consec_losses:
                self._entries_disabled = True
        else:
            self._consec_losses = 0

        if self._daily_pnl_pct <= -abs(self.max_daily_loss_pct):
            self._entries_disabled = True
