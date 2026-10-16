"""Trend Pullback Breakout — high-quality trend + controlled pullback + breakout confirm (long-only).

Code: SWING-TREND-PULLBACK | id: trend_pullback

Higher-TF note: Angel swing desk loads daily ONE_DAY bars only (no ONE_WEEK in interval map).
Weekly trend is approximated via daily EMA200 level + slope — we never claim weekly bars were used.
"""

from __future__ import annotations

import logging
from enum import Enum
from typing import Any

import pandas as pd

from trading_shared.strategies.swing_desk.exits import layered_exit_check, update_trailing_layers
from trading_shared.strategies.swing_desk.session import swing_high, swing_low
from trading_shared.strategies.swing_desk.sizing import atr_stop
from trading_shared.strategies.swing_desk.strategies.base import SwingSignal, SwingStrategy
from trading_shared.strategies.ta import macd

logger = logging.getLogger(__name__)

# --- Configurable defaults (module constants; desk risk_pct remains 0.75) ---
ATR_STOP_MULT = 1.5
TRAIL_ATR_MULT = 2.0
BREAKEVEN_R = 1.5
TARGET_R = 2.5
MAX_HOLD_DAYS = 20
COOLDOWN_BARS = 3
MIN_ENTRY_SCORE = 75.0
RVOL_MIN = 1.2
MAX_PULLBACK_PCT = 10.0
MAX_EXTENSION_ATR = 2.5  # anti-chase vs EMA20
ATR_PCT_MIN = 1.0
ATR_PCT_MAX = 5.5
RSI_PREF_LOW = 50.0
RSI_PREF_HIGH = 75.0
RSI_CHASE_MAX = 80.0
RSI_HARD_FLOOR = 40.0
RS_LOOKBACK = 60  # stock return proxy; desk may also apply Nifty RS
MIN_LIQUIDITY_INR = 20_000_000.0  # avg20 vol * close
PULLBACK_LOOKBACK = 25
IMPULSE_LOOKBACK = 15
EMA_SLOPE_BARS = 5
USE_MACD = True


class SetupPhase(str, Enum):
    IDLE = "idle"
    TREND_OK = "trend_ok"
    PULLBACK = "pullback"
    CONFIRM = "confirm"
    ENTRY = "entry"
    REJECT = "reject"


def _f(row: pd.Series, key: str, default: float | None = None) -> float | None:
    if key not in row.index:
        return default
    val = row[key]
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return default
    try:
        out = float(val)
    except (TypeError, ValueError):
        return default
    if pd.isna(out):
        return default
    return out


def _ema_sloping_up(series: pd.Series, idx: int, bars: int = EMA_SLOPE_BARS) -> bool:
    if idx < bars:
        return False
    cur = float(series.iloc[idx])
    past = float(series.iloc[idx - bars])
    if pd.isna(cur) or pd.isna(past):
        return False
    return cur > past


def _ensure_macd(df: pd.DataFrame) -> pd.DataFrame:
    if "macd" in df.columns and "macd_signal" in df.columns:
        return df
    out = df
    # Avoid mutating shared frames mid-backtest when columns already present on a copy path
    if "macd" not in out.columns:
        macd_df = macd(out["close"])
        out = out.copy()
        out["macd"] = macd_df["macd"]
        out["macd_signal"] = macd_df["signal"]
        out["macd_hist"] = macd_df["hist"]
    return out


def find_impulse_peak_idx(df: pd.DataFrame, idx: int, lookback: int = PULLBACK_LOOKBACK) -> int | None:
    """Highest close in [idx-lookback, idx) — excludes current bar (no future)."""
    if idx < 2:
        return None
    start = max(0, idx - lookback)
    end = idx  # exclusive of current
    if end <= start:
        return None
    window = df["close"].iloc[start:end]
    if window.empty:
        return None
    rel = int(window.values.argmax())
    return start + rel


def pullback_metrics(df: pd.DataFrame, idx: int, peak_idx: int) -> dict[str, Any]:
    """Depth / ATR / volume character of the pullback from peak to current (past bars only)."""
    peak_close = float(df["close"].iloc[peak_idx])
    close = float(df["close"].iloc[idx])
    atr_val = float(df["atr14"].iloc[idx] or 0)
    depth_pct = ((peak_close - close) / peak_close * 100.0) if peak_close > 0 else 0.0
    depth_atr = ((peak_close - close) / atr_val) if atr_val > 0 else 0.0

    pb_slice = df.iloc[peak_idx : idx + 1]
    impulse_start = max(0, peak_idx - IMPULSE_LOOKBACK)
    impulse_slice = df.iloc[impulse_start:peak_idx]
    pb_vol = float(pb_slice["volume"].mean()) if len(pb_slice) else 0.0
    imp_vol = float(impulse_slice["volume"].mean()) if len(impulse_slice) else pb_vol
    declining_vol = pb_vol <= imp_vol * 1.05 if imp_vol > 0 else True

    return {
        "peak_idx": peak_idx,
        "peak_close": peak_close,
        "depth_pct": depth_pct,
        "depth_atr": depth_atr,
        "declining_vol": declining_vol,
        "pb_vol": pb_vol,
        "imp_vol": imp_vol,
    }


def near_support(df: pd.DataFrame, idx: int, atr_val: float) -> tuple[bool, float | None, str]:
    """Support at EMA20/50, recent swing low, or prior breakout (high_close_20) — past only."""
    row = df.iloc[idx]
    close = float(row["close"])
    low = float(row["low"])
    ema20 = _f(row, "ema20")
    ema50 = _f(row, "ema50")
    prior_bo = _f(row, "high_close_20")
    sw = swing_low(df, idx, 8)
    band = max(atr_val * 0.75, close * 0.008) if atr_val > 0 else close * 0.01

    candidates: list[tuple[str, float]] = []
    if ema20 and ema20 < close:
        candidates.append(("ema20", ema20))
    if ema50 and ema50 < close:
        candidates.append(("ema50", ema50))
    if sw and sw < close:
        candidates.append(("swing_low", sw))
    if prior_bo and prior_bo < close:
        # Prior breakout as support after pullback toward old high
        candidates.append(("prior_breakout", prior_bo))

    for name, level in candidates:
        if abs(low - level) <= band or abs(close - level) <= band * 1.25:
            return True, level, name
    # Soft: close still above EMA20 within 1.25 ATR
    if ema20 and atr_val > 0 and close >= ema20 - 0.25 * atr_val and close <= ema20 + 1.25 * atr_val:
        return True, ema20, "ema20_zone"
    return False, None, ""


def compute_entry_score(
    *,
    trend_stack: bool,
    slopes_ok: bool,
    htf_ok: bool,
    rs_proxy: float,
    pullback_ok: bool,
    declining_vol: bool,
    rvol: float,
    rsi_val: float,
    macd_ok: bool | None,
    atr_pct: float,
    extension_atr: float,
    support_ok: bool,
) -> tuple[float, dict[str, float]]:
    """Strategy-local 0–100 quality score (independent of desk score_candidate)."""
    parts: dict[str, float] = {}
    parts["trend"] = 18.0 if trend_stack else 0.0
    parts["slopes"] = 10.0 if slopes_ok else 0.0
    parts["htf"] = 10.0 if htf_ok else 0.0
    parts["rs"] = max(0.0, min(12.0, (rs_proxy + 2) / 12 * 12)) if rs_proxy > -5 else 0.0
    parts["pullback"] = 15.0 if pullback_ok else 0.0
    parts["pb_vol"] = 5.0 if declining_vol else 2.0
    parts["rvol"] = min(10.0, max(0.0, (rvol - 0.8) / 1.0 * 10))
    if RSI_PREF_LOW <= rsi_val <= RSI_PREF_HIGH:
        parts["rsi"] = 8.0
    elif 45 <= rsi_val < RSI_PREF_LOW:
        parts["rsi"] = 4.0
    else:
        parts["rsi"] = 0.0
    if macd_ok is True:
        parts["macd"] = 5.0
    elif macd_ok is False:
        parts["macd"] = 0.0
    else:
        parts["macd"] = 2.5  # optional / unavailable
    if ATR_PCT_MIN <= atr_pct <= ATR_PCT_MAX:
        parts["atr"] = 5.0
    else:
        parts["atr"] = 1.0
    parts["anti_chase"] = 5.0 if extension_atr <= MAX_EXTENSION_ATR else 0.0
    parts["support"] = 7.0 if support_ok else 0.0
    total = round(sum(parts.values()), 2)
    return min(100.0, total), parts


class TrendPullbackStrategy(SwingStrategy):
    id = "trend_pullback"
    code = "SWING-TREND-PULLBACK"
    max_hold_days = MAX_HOLD_DAYS
    cooldown_bars = COOLDOWN_BARS
    preferred_rs_lookback = RS_LOOKBACK

    def __init__(self) -> None:
        self.last_reject: dict[str, Any] = {}
        self.last_accept: dict[str, Any] = {}
        self.last_phase: str = SetupPhase.IDLE.value

    def _reject(self, code: str, **extra: Any) -> None:
        self.last_reject = {"code": code, **extra}
        self.last_phase = SetupPhase.REJECT.value
        logger.debug("swing_tp_reject %s %s", code, extra)

    def try_entry(self, df: pd.DataFrame, idx: int, in_position: bool) -> SwingSignal | None:
        self.last_reject = {}
        self.last_accept = {}
        self.last_phase = SetupPhase.IDLE.value

        if in_position:
            self._reject("in_position")
            return None
        if df is None or df.empty or idx < 210:
            self._reject("insufficient_bars", idx=idx)
            return None
        if idx >= len(df):
            self._reject("idx_oob")
            return None

        work = _ensure_macd(df) if USE_MACD else df
        row = work.iloc[idx]
        prev = work.iloc[idx - 1]

        close = _f(row, "close")
        high = _f(row, "high")
        low = _f(row, "low")
        volume = _f(row, "volume")
        ema20 = _f(row, "ema20")
        ema50 = _f(row, "ema50")
        ema200 = _f(row, "ema200")
        atr_val = _f(row, "atr14")
        rsi_val = _f(row, "rsi14")
        vol_avg = _f(row, "vol_avg20")
        prev_high = _f(prev, "high")

        # Fail-safe: missing / stale core fields → NO TRADE
        required = [close, high, low, volume, ema20, ema50, ema200, atr_val, rsi_val, vol_avg, prev_high]
        if any(v is None or v <= 0 for v in (close, high, low, ema20, ema50, ema200, atr_val, vol_avg)):
            self._reject("missing_or_stale_data")
            return None
        if rsi_val is None or volume is None or prev_high is None:
            self._reject("missing_or_stale_data")
            return None

        assert close is not None and atr_val is not None and ema20 is not None
        assert ema50 is not None and ema200 is not None and vol_avg is not None
        assert rsi_val is not None and volume is not None and prev_high is not None

        # --- Phase TREND_OK: stack + slopes + HTF proxy (daily EMA200) ---
        trend_stack = ema20 > ema50 > ema200 and close > ema200
        if not trend_stack:
            self._reject("trend_stack_fail", ema20=ema20, ema50=ema50, ema200=ema200)
            return None

        slopes_ok = (
            _ema_sloping_up(work["ema20"], idx, 3)
            and _ema_sloping_up(work["ema50"], idx, EMA_SLOPE_BARS)
            and _ema_sloping_up(work["ema200"], idx, EMA_SLOPE_BARS)
        )
        if not slopes_ok:
            self._reject("ema_slopes_fail")
            return None

        htf_ok = close > ema200 and _ema_sloping_up(work["ema200"], idx, EMA_SLOPE_BARS)
        if not htf_ok:
            self._reject("htf_proxy_fail")
            return None
        self.last_phase = SetupPhase.TREND_OK.value

        # 60d stock return proxy (Nifty RS applied at desk when available)
        if idx >= RS_LOOKBACK + 1:
            past = float(work["close"].iloc[idx - RS_LOOKBACK])
            rs_proxy = (close / past - 1.0) * 100.0 if past > 0 else 0.0
        else:
            self._reject("rs_lookback_insufficient")
            return None
        if rs_proxy < 0:
            self._reject("rs_proxy_negative", rs_proxy=round(rs_proxy, 3))
            return None

        # Liquidity
        liquidity = vol_avg * close
        if liquidity < MIN_LIQUIDITY_INR:
            self._reject("liquidity", liquidity=round(liquidity, 0))
            return None

        atr_pct = atr_val / close * 100.0
        if atr_pct < ATR_PCT_MIN or atr_pct > ATR_PCT_MAX:
            self._reject("atr_pct_bounds", atr_pct=round(atr_pct, 3))
            return None

        # Anti-chase vs EMA20
        extension_atr = (close - ema20) / atr_val
        if extension_atr > MAX_EXTENSION_ATR:
            self._reject("anti_chase", extension_atr=round(extension_atr, 3))
            return None

        # RSI secondary
        if rsi_val > RSI_CHASE_MAX:
            self._reject("rsi_chase", rsi=rsi_val)
            return None
        if rsi_val < RSI_HARD_FLOOR:
            self._reject("rsi_floor", rsi=rsi_val)
            return None

        # Optional MACD — soft score only (never hard-reject)
        macd_ok: bool | None = None
        if USE_MACD and "macd" in work.columns and "macd_signal" in work.columns:
            m = _f(row, "macd")
            ms = _f(row, "macd_signal")
            mh = _f(row, "macd_hist")
            if m is not None and ms is not None:
                macd_ok = m >= ms or (mh is not None and mh >= 0)

        # --- Phase PULLBACK ---
        peak_idx = find_impulse_peak_idx(work, idx, PULLBACK_LOOKBACK)
        if peak_idx is None or peak_idx >= idx - 2:
            self._reject("no_pullback_peak")
            return None
        pb = pullback_metrics(work, idx, peak_idx)
        if pb["depth_pct"] <= 0.3:
            self._reject("pullback_too_shallow", depth_pct=pb["depth_pct"])
            return None
        if pb["depth_pct"] > MAX_PULLBACK_PCT:
            self._reject("pullback_too_deep", depth_pct=round(pb["depth_pct"], 2))
            return None
        # ATR-normalized: prefer 0.8–4.5 ATR pullbacks
        if pb["depth_atr"] > 4.5:
            self._reject("pullback_atr_deep", depth_atr=round(pb["depth_atr"], 2))
            return None

        support_ok, support_level, support_name = near_support(work, idx, atr_val)
        if not support_ok:
            self._reject("no_support")
            return None
        self.last_phase = SetupPhase.PULLBACK.value

        # Prefer declining pullback volume (soft: score hit only; hard reject if surge > 1.4x impulse)
        if not pb["declining_vol"] and pb["imp_vol"] > 0 and pb["pb_vol"] > pb["imp_vol"] * 1.4:
            self._reject("pullback_volume_surge")
            return None

        # --- Phase CONFIRM: break prev-day high or consolidation high ---
        consol_high = swing_high(work, idx - 1, 5)  # past bars only (through prev)
        break_prev = close > prev_high
        break_consol = close > consol_high
        if not (break_prev or break_consol):
            self._reject("no_breakout_confirm", prev_high=prev_high, consol_high=consol_high)
            return None

        # Close confirmation: close near highs of the day (not a weak wick break)
        if high > low and (close - low) / (high - low) < 0.45:
            self._reject("weak_close_confirm")
            return None
        self.last_phase = SetupPhase.CONFIRM.value

        rvol = volume / vol_avg if vol_avg > 0 else 0.0
        if rvol < RVOL_MIN:
            self._reject("rvol", rvol=round(rvol, 3))
            return None

        score, score_parts = compute_entry_score(
            trend_stack=trend_stack,
            slopes_ok=slopes_ok,
            htf_ok=htf_ok,
            rs_proxy=rs_proxy,
            pullback_ok=True,
            declining_vol=bool(pb["declining_vol"]),
            rvol=rvol,
            rsi_val=rsi_val,
            macd_ok=macd_ok,
            atr_pct=atr_pct,
            extension_atr=extension_atr,
            support_ok=support_ok,
        )
        if score < MIN_ENTRY_SCORE:
            self._reject("entry_score", score=score, parts=score_parts)
            return None

        structural = support_level if support_level and support_level < close else swing_low(work, idx, 8)
        stop = atr_stop(close, atr_val, mult=ATR_STOP_MULT, floor_stop=structural)
        if stop >= close or (close - stop) <= 0:
            self._reject("invalid_stop", stop=stop)
            return None

        self.last_phase = SetupPhase.ENTRY.value
        self.last_accept = {
            "score": score,
            "parts": score_parts,
            "support": support_name,
            "rs_proxy": round(rs_proxy, 3),
            "rvol": round(rvol, 3),
            "depth_pct": round(pb["depth_pct"], 2),
            "htf_proxy": "daily_ema200_slope",
            "weekly_bars": False,
        }
        logger.info(
            "swing_tp_accept score=%s support=%s rvol=%s depth_pct=%s",
            score,
            support_name,
            round(rvol, 2),
            round(pb["depth_pct"], 2),
        )

        return SwingSignal(
            entry=close,
            stoploss=stop,
            strategy_id=self.id,
            strategy_code=self.code,
            max_hold_days=self.max_hold_days,
            use_chandelier=True,
            chandelier_atr_mult=TRAIL_ATR_MULT,
        )

    def update_position(self, position: dict, row: pd.Series) -> None:
        """ATR chandelier + EMA20/swing trail; BE at 1.5R (strategy-specific)."""
        update_trailing_layers(position, row, breakeven_r=BREAKEVEN_R)
        close = float(row["close"])
        atr_val = float(row.get("atr14") or 0)
        ema20 = float(row.get("ema20") or close)
        current_stop = float(position.get("stoploss") or 0)

        trails = [current_stop]
        if atr_val > 0:
            # Soft EMA20 trail: stop just under EMA20
            trails.append(ema20 - 0.15 * atr_val)
        # Structural swing from position metadata if provided
        sw = position.get("trail_swing_low")
        if sw is not None and float(sw) < close:
            trails.append(float(sw))

        new_stop = max(trails)
        if new_stop > current_stop and new_stop < close:
            position["stoploss"] = round(new_stop, 2)

    def try_exit(self, position: dict, df: pd.DataFrame, idx: int) -> tuple[float, str] | None:
        if idx < 1 or idx >= len(df):
            return None
        row = df.iloc[idx]
        prev = df.iloc[idx - 1]

        # Refresh structural trail low (past-looking swing)
        position["trail_swing_low"] = swing_low(df, idx, 5)
        self.update_position(position, row)

        hit = layered_exit_check(
            position,
            df,
            idx,
            target_r=TARGET_R,
            time_stop_fraction=0.7,
        )
        if hit:
            return hit

        # Thesis failure: close below EMA50 or EMA20/50 bearish cross
        ema20 = _f(row, "ema20")
        ema50 = _f(row, "ema50")
        prev_ema20 = _f(prev, "ema20")
        prev_ema50 = _f(prev, "ema50")
        close = _f(row, "close")
        if close is not None and ema50 is not None and close < ema50:
            return float(close), "thesis_fail_ema50"
        if (
            prev_ema20 is not None
            and prev_ema50 is not None
            and ema20 is not None
            and ema50 is not None
            and prev_ema20 >= prev_ema50
            and ema20 < ema50
        ):
            return float(close or row["close"]), "thesis_fail_ema_cross"
        return None
