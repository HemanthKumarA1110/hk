"""Price trailing stop for swing and intraday equity positions.

The stop ratchets in the trade's favour and never loosens.
Entry signals are not created here. The strategy stop stays the starting stop
unless the configured initial percent is tighter.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from trading_shared.strategies.scalping_desk.premium_trailing import (
    merge_dynamic_trailing,
    momentum_status,
)


def equity_trailing_defaults() -> dict[str, Any]:
    settings = merge_dynamic_trailing(None)
    settings["atr_source"] = "premium"
    return settings


def update_equity_trail(
    position: dict[str, Any],
    *,
    price: float,
    high: float | None = None,
    low: float | None = None,
    open_price: float | None = None,
    config: dict[str, Any] | None = None,
    features: dict[str, Any] | None = None,
    atr: float | None = None,
    stale: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Update one equity position. Returns the position plus exit/reason/fill."""
    settings = merge_dynamic_trailing({"dynamic_trailing": config or {}})
    out = dict(position)
    side = str(out.get("side") or "BUY").upper()
    long = side != "SELL"
    if out.get("exit_pending"):
        out["trailing_status"] = "exit_pending"
        return {
            "trade": out,
            "exit": True,
            "reason": str(out.get("exit_pending_reason") or "exit_pending"),
            "fill": None,
            "stale": stale,
        }

    entry = float(out.get("entry_price") or out.get("entry") or 0)
    mark = float(price or 0)
    if entry <= 0 or mark <= 0:
        return {"trade": out, "exit": False, "reason": "", "fill": None, "stale": stale}
    if stale:
        out["trailing_status"] = "stale"
        out["mark_stale"] = True
        return {"trade": out, "exit": False, "reason": "stale_price", "fill": None, "stale": True}

    bar_high = float(high) if high and float(high) > 0 else mark
    bar_low = float(low) if low and float(low) > 0 else mark
    bar_open = float(open_price) if open_price and float(open_price) > 0 else mark
    strategy_stop = float(out.get("initial_stoploss") or out.get("initial_stop") or out.get("stoploss") or 0)

    initial = float(out.get("dynamic_initial_sl") or 0)
    if initial <= 0:
        pct_stop = entry * (1 - settings["initial_sl_pct"] / 100.0) if long else entry * (1 + settings["initial_sl_pct"] / 100.0)
        if strategy_stop > 0 and long:
            initial = max(strategy_stop, pct_stop) if pct_stop < entry else strategy_stop
        elif strategy_stop > 0:
            initial = min(strategy_stop, pct_stop) if pct_stop > entry else strategy_stop
        else:
            initial = pct_stop
        initial = round(initial, 4)
        out["dynamic_initial_sl"] = initial
        out["dynamic_sl"] = initial
        out["highest_price"] = max(entry, bar_high) if long else entry
        out["lowest_price"] = min(entry, bar_low) if not long else entry
        out["trailing_active"] = False
        out["trail_updates"] = list(out.get("trail_updates") or [])

    previous_sl = float(out.get("dynamic_sl") or initial)
    # Check the stop that was already in force before this bar can raise it.
    if long and bar_low <= previous_sl:
        fill = bar_open if bar_open <= previous_sl else previous_sl
        out["stoploss"] = previous_sl
        out["dynamic_sl"] = previous_sl
        return {"trade": out, "exit": True, "reason": "dynamic_trail_sl", "fill": round(fill, 4), "stale": False}
    if not long and bar_high >= previous_sl:
        fill = bar_open if bar_open >= previous_sl else previous_sl
        out["stoploss"] = previous_sl
        out["dynamic_sl"] = previous_sl
        return {"trade": out, "exit": True, "reason": "dynamic_trail_sl", "fill": round(fill, 4), "stale": False}

    if long:
        extreme = max(float(out.get("highest_price") or entry), bar_high, entry)
    else:
        extreme = min(float(out.get("lowest_price") or entry), bar_low, entry)
    status = momentum_status(features)
    distance = settings["trail_pct"]
    if settings["momentum_tightening"] and status == "weak":
        distance = settings["tight_trail_pct"]
    if long:
        peak_profit_pct = (extreme - entry) / entry * 100.0
        lock = entry * (1 + settings["profit_lock_pct"] / 100.0)
    else:
        peak_profit_pct = (entry - extreme) / entry * 100.0
        lock = entry * (1 - settings["profit_lock_pct"] / 100.0)
    active = bool(out.get("trailing_active")) or peak_profit_pct >= settings["activation_pct"]

    atr_value = float(atr or 0)
    method = settings["method"]
    if long:
        pct_sl = extreme * (1 - distance / 100.0)
        points_sl = extreme - settings["trail_points"]
        atr_sl = extreme - atr_value * settings["atr_multiplier"] if atr_value > 0 else pct_sl
        if method == "points":
            candidate = points_sl
        elif method == "atr":
            candidate = atr_sl
        elif method == "hybrid":
            candidate = max(pct_sl, atr_sl)
        else:
            candidate = pct_sl
        if active:
            new_sl = max(previous_sl, lock, candidate, initial)
        else:
            new_sl = max(previous_sl, initial)
        if new_sl + 1e-9 < previous_sl:
            new_sl = previous_sl
    else:
        pct_sl = extreme * (1 + distance / 100.0)
        points_sl = extreme + settings["trail_points"]
        atr_sl = extreme + atr_value * settings["atr_multiplier"] if atr_value > 0 else pct_sl
        if method == "points":
            candidate = points_sl
        elif method == "atr":
            candidate = atr_sl
        elif method == "hybrid":
            candidate = min(pct_sl, atr_sl)
        else:
            candidate = pct_sl
        if active:
            new_sl = min(previous_sl, lock, candidate, initial)
        else:
            new_sl = min(previous_sl, initial)
        if new_sl > previous_sl + 1e-9:
            new_sl = previous_sl

    new_sl = round(new_sl, 4)
    updates = list(out.get("trail_updates") or [])
    moved = (long and new_sl > previous_sl + 0.009) or ((not long) and new_sl < previous_sl - 0.009)
    if active and not out.get("trailing_active"):
        out["trailing_activated_at"] = (now or datetime.now(timezone.utc)).isoformat()
    if moved:
        updates.append(
            {
                "at": (now or datetime.now(timezone.utc)).isoformat(),
                "sl": new_sl,
                "extreme": round(extreme, 4),
                "price": round(mark, 4),
                "method": method,
                "momentum": status,
            }
        )
    out["trail_updates"] = updates[-40:]
    if long:
        out["highest_price"] = round(extreme, 4)
    else:
        out["lowest_price"] = round(extreme, 4)
    out["dynamic_sl"] = new_sl
    out["stoploss"] = new_sl
    out["trailing_active"] = active
    out["trailing_method"] = method
    out["momentum_status"] = status
    out["profit_pct"] = round(((mark - entry) / entry * 100.0) if long else ((entry - mark) / entry * 100.0), 2)
    locked = (new_sl - entry) if long else (entry - new_sl)
    out["locked_profit"] = round(max(locked, 0.0), 4)
    out["trailing_status"] = "active" if active else "initial"
    out["fixed_target_enabled"] = settings["fixed_target_enabled"]
    return {"trade": out, "exit": False, "reason": "", "fill": None, "stale": False}


def row_features(row: Any) -> dict[str, Any] | None:
    """Build momentum inputs from an enriched bar. Missing fields stay unused."""
    if row is None:
        return None
    close = row.get("close") if hasattr(row, "get") else None
    if close in (None, ""):
        return None
    ema20 = row.get("ema20")
    if ema20 in (None, ""):
        ema20 = row.get("ema21")
    rsi = row.get("rsi")
    if rsi in (None, ""):
        rsi = row.get("rsi14")
    return {
        "close": close,
        "vwap": row.get("vwap"),
        "ema9": row.get("ema9"),
        "ema20": ema20,
        "rsi": rsi,
        "volume_ratio": row.get("volume_ratio") or 1,
    }


def row_atr(row: Any) -> float:
    if row is None or not hasattr(row, "get"):
        return 0.0
    for key in ("atr14", "atr"):
        value = row.get(key)
        if value not in (None, ""):
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0
    return 0.0
