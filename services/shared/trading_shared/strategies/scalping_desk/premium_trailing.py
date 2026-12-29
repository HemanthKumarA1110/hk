"""Premium trailing stop for long CE/PE scalps.

The stop is raised from the option premium. It never moves down.
Entry signals are not created here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def dynamic_trailing_defaults() -> dict[str, Any]:
    return {
        "initial_sl_pct": 10.0,
        "activation_pct": 10.0,
        "profit_lock_pct": 0.0,
        "trail_pct": 8.0,
        "tight_trail_pct": 5.0,
        "momentum_tightening": True,
        "fixed_target_enabled": True,
        "method": "percentage",
        "trail_points": 8.0,
        "atr_multiplier": 1.0,
        "atr_source": "premium",
        "slippage_pct": 0.05,
    }


def merge_dynamic_trailing(config: dict[str, Any] | None) -> dict[str, Any]:
    saved = {}
    if isinstance(config, dict):
        raw = config.get("dynamic_trailing")
        if isinstance(raw, dict):
            saved = raw
    merged = {**dynamic_trailing_defaults(), **saved}
    method = str(merged.get("method") or "percentage")
    if method not in {"percentage", "points", "atr", "hybrid"}:
        method = "percentage"
    merged["method"] = method
    source = str(merged.get("atr_source") or "premium")
    merged["atr_source"] = source if source in {"premium", "underlying"} else "premium"
    for key in (
        "initial_sl_pct",
        "activation_pct",
        "profit_lock_pct",
        "trail_pct",
        "tight_trail_pct",
        "trail_points",
        "atr_multiplier",
        "slippage_pct",
    ):
        merged[key] = max(float(merged.get(key) or 0), 0.0)
    merged["momentum_tightening"] = bool(merged.get("momentum_tightening", True))
    merged["fixed_target_enabled"] = bool(merged.get("fixed_target_enabled", True))
    return merged


def momentum_status(features: dict[str, Any] | None) -> str:
    """Strong when the existing index indicators agree. Missing data stays unknown."""
    if not features:
        return "unknown"
    needed = ("close", "vwap", "ema9", "ema20", "rsi")
    if any(features.get(key) in (None, "") for key in needed):
        return "unknown"
    close = float(features["close"])
    strong = (
        close >= float(features["vwap"])
        and float(features["ema9"]) >= float(features["ema20"])
        and float(features["rsi"]) >= 55
        and float(features.get("volume_ratio") or 1) >= 0.8
    )
    return "strong" if strong else "weak"


def update_premium_trail(
    trade: dict[str, Any],
    *,
    price: float,
    bid: float | None = None,
    config: dict[str, Any] | None = None,
    features: dict[str, Any] | None = None,
    premium_atr: float | None = None,
    underlying_atr: float | None = None,
    stale: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Update one long option. Returns the trade plus exit/reason."""
    settings = merge_dynamic_trailing(config)
    out = dict(trade)
    if out.get("exit_pending"):
        out["trailing_status"] = "exit_pending"
        return {"trade": out, "exit": True, "reason": str(out.get("exit_pending_reason") or "exit_pending"), "stale": stale}

    entry = float(out.get("entry") or 0)
    if entry <= 0 or price <= 0:
        return {"trade": out, "exit": False, "reason": "", "stale": stale}

    executable = float(bid) if bid and float(bid) > 0 else float(price)
    if stale:
        out["trailing_status"] = "stale"
        out["mark_stale"] = True
        return {"trade": out, "exit": False, "reason": "stale_price", "stale": True}

    initial = float(out.get("dynamic_initial_sl") or 0)
    if initial <= 0:
        initial = round(entry * (1 - settings["initial_sl_pct"] / 100.0), 4)
        out["dynamic_initial_sl"] = initial
        out["dynamic_sl"] = max(float(out.get("dynamic_sl") or 0), initial)
        out["highest_premium"] = max(entry, executable)
        out["trailing_active"] = False
        out["trail_updates"] = list(out.get("trail_updates") or [])

    previous_sl = float(out.get("dynamic_sl") or initial)
    highest = max(float(out.get("highest_premium") or entry), executable, entry)
    status = momentum_status(features)
    distance = settings["trail_pct"]
    if settings["momentum_tightening"] and status == "weak":
        distance = settings["tight_trail_pct"]
    peak_profit_pct = (highest - entry) / entry * 100.0
    active = bool(out.get("trailing_active")) or peak_profit_pct >= settings["activation_pct"]
    lock = entry * (1 + settings["profit_lock_pct"] / 100.0)

    atr_value = float(premium_atr or 0)
    if settings["atr_source"] == "underlying":
        atr_value = float(underlying_atr or 0)
    pct_sl = highest * (1 - distance / 100.0)
    points_sl = highest - settings["trail_points"]
    atr_sl = highest - atr_value * settings["atr_multiplier"] if atr_value > 0 else pct_sl
    method = settings["method"]
    if method == "points":
        candidate = points_sl
    elif method == "atr":
        candidate = atr_sl
    elif method == "hybrid":
        candidate = max(pct_sl, atr_sl)
    else:
        candidate = pct_sl

    if active:
        candidate = max(candidate, lock, initial)
        new_sl = max(previous_sl, lock, candidate)
    else:
        new_sl = max(previous_sl, initial)

    new_sl = round(new_sl, 4)
    if new_sl + 1e-9 < previous_sl:
        new_sl = previous_sl

    updates = list(out.get("trail_updates") or [])
    if active and not out.get("trailing_active"):
        out["trailing_activated_at"] = (now or datetime.now(timezone.utc)).isoformat()
    if new_sl > previous_sl + 0.009:
        updates.append(
            {
                "at": (now or datetime.now(timezone.utc)).isoformat(),
                "sl": new_sl,
                "highest": round(highest, 4),
                "price": round(executable, 4),
                "method": method,
                "momentum": status,
            }
        )
    out["trail_updates"] = updates[-40:]
    out["highest_premium"] = round(highest, 4)
    out["dynamic_sl"] = new_sl
    out["stoploss"] = new_sl
    out["trailing_active"] = active
    out["trailing_method"] = method
    out["momentum_status"] = status
    out["profit_pct"] = round((executable - entry) / entry * 100.0, 2)
    out["locked_profit"] = round(max(new_sl - entry, 0.0), 4)
    out["trailing_status"] = "active" if active else "initial"
    out["fixed_target_enabled"] = settings["fixed_target_enabled"]
    marks = list(out.get("premium_marks") or [])
    marks.append(round(executable, 4))
    out["premium_marks"] = marks[-20:]

    slip = settings["slippage_pct"] / 100.0
    exit_price = executable * (1 - slip)
    if exit_price <= new_sl:
        return {"trade": out, "exit": True, "reason": "dynamic_trail_sl", "stale": False}
    return {"trade": out, "exit": False, "reason": "", "stale": False}


def premium_atr(marks: list[float] | None) -> float:
    values = [float(item) for item in (marks or []) if float(item) > 0]
    if len(values) < 2:
        return 0.0
    diffs = [abs(values[i] - values[i - 1]) for i in range(1, len(values))]
    window = diffs[-14:]
    return sum(window) / len(window) if window else 0.0
