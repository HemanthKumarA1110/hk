"""AI daily stop — end trading early after successful streak, based on market conditions."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from trading_shared.strategies.scalping_desk.constants import DEFAULT_MAX_TRADES

IST = ZoneInfo("Asia/Kolkata")

AI_DAILY_STOP_THRESHOLD = 72


def trading_day_key(now: datetime | None = None) -> str:
    now = now or datetime.now(IST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=IST)
    else:
        now = now.astimezone(IST)
    return now.strftime("%Y-%m-%d")


def maybe_reset_daily_state(state: dict[str, Any]) -> dict[str, Any]:
    """Reset daily counters when IST trading day rolls over."""
    today = trading_day_key()
    if state.get("trading_day") == today:
        return state
    state["trading_day"] = today
    state["daily_pnl"] = 0
    state["trades_today"] = 0
    state["wins_today"] = 0
    state["consecutive_wins"] = 0
    state["consecutive_losses"] = 0
    # UI "Today's History" reads trade_history — clear prior-day rows on rollover.
    state["trade_history"] = []
    state["ai_daily_stop"] = False
    state["ai_daily_stop_reason"] = None
    state["ai_daily_stop_confidence"] = 0
    state["ai_daily_stop_at"] = None
    state["session_start_capital"] = None
    state["session_capital_source"] = None
    state["session_capital_broker"] = None
    return state


def apply_fresh_session(state: dict[str, Any]) -> dict[str, Any]:
    """Start a fresh auto-trade session within the same trading day.

    Zeroes every counter the count/capital guards read (trades_today,
    daily_pnl, win/loss streaks, AI daily stop, last-trade gap, session
    capital anchor) and archives closed history so it no longer counts.
    Market/session/expiry/stream guards are untouched. Active trades are
    the caller's responsibility — never reset under an open position.
    """
    before = {
        "daily_pnl": float(state.get("daily_pnl") or 0),
        "trades_today": int(state.get("trades_today") or 0),
        "wins_today": int(state.get("wins_today") or 0),
        "history_count": len(state.get("trade_history") or []),
    }
    now = datetime.now(IST)
    archived = list(state.get("archived_trade_history") or [])
    archived.extend(state.get("trade_history") or [])
    state["archived_trade_history"] = archived[-200:]
    state["archived_sessions"] = (
        list(state.get("archived_sessions") or [])
        + [{"refreshed_at": now.isoformat(), **before}]
    )[-30:]
    state["trade_history"] = []
    state["daily_pnl"] = 0
    state["trades_today"] = 0
    state["wins_today"] = 0
    state["consecutive_wins"] = 0
    state["consecutive_losses"] = 0
    state["ai_daily_stop"] = False
    state["ai_daily_stop_reason"] = None
    state["ai_daily_stop_confidence"] = 0
    state["ai_daily_stop_at"] = None
    state["last_trade_at"] = None
    state["last_live_entry_failure"] = None
    state["session_start_capital"] = None
    state["session_capital_source"] = None
    state["session_capital_broker"] = None
    state.pop("broker_cash_cached", None)
    state.pop("broker_cash_fetched_at", None)
    state["trading_day"] = trading_day_key(now)
    state["session_epoch"] = int(state.get("session_epoch") or 0) + 1
    state["session_refreshed_at"] = now.isoformat()
    return {
        "session_epoch": state["session_epoch"],
        "refreshed_at": state["session_refreshed_at"],
        "before": before,
        "archived_trades": before["history_count"],
    }


def today_trade_history(state: dict[str, Any], limit: int = 50) -> list[dict[str, Any]]:
    """Return closed trades for the current IST trading day only."""
    today = trading_day_key()
    out: list[dict[str, Any]] = []
    for trade in state.get("trade_history") or []:
        if not isinstance(trade, dict):
            continue
        day = trade.get("trading_day") or trade.get("day")
        if day == today:
            out.append(trade)
            continue
        if day:
            continue
        # Legacy rows without a day stamp: keep only if timestamp falls on today.
        raw_ts = trade.get("closed_at") or trade.get("exit_at") or trade.get("timestamp")
        if not raw_ts:
            continue
        try:
            ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=IST)
            if ts.astimezone(IST).strftime("%Y-%m-%d") == today:
                out.append(trade)
        except (TypeError, ValueError):
            continue
    return out[-limit:]


def record_trade_result(state: dict[str, Any], pnl: float) -> dict[str, Any]:
    """Update win/loss streak counters after a closed trade."""
    if pnl > 0:
        state["consecutive_wins"] = int(state.get("consecutive_wins") or 0) + 1
        state["consecutive_losses"] = 0
    else:
        state["consecutive_wins"] = 0
        state["consecutive_losses"] = int(state.get("consecutive_losses") or 0) + 1
    return state


def ai_daily_stop_is_enabled(config: dict[str, Any] | None) -> bool:
    """Desk toggle — default ON so existing desks keep current early-stop behavior."""
    if not config:
        return True
    return bool(config.get("ai_daily_stop_enabled", True))


def evaluate_ai_daily_stop(
    state: dict[str, Any],
    config: dict[str, Any],
    market_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    AI decides whether to stop trading for the day after early wins.
    max_trades_per_day is a ceiling — not a target to fill.
    Set ai_daily_stop_enabled=False on desk config to skip this filter.
    """
    ctx = market_context or {}
    trades_today = int(state.get("trades_today") or 0)
    wins_today = int(state.get("wins_today") or 0)
    consecutive_wins = int(state.get("consecutive_wins") or 0)
    daily_pnl = float(state.get("daily_pnl") or 0)
    capital = float(config.get("capital") or 100_000)
    raw_max_trades = config.get("max_trades_per_day")
    max_trades = DEFAULT_MAX_TRADES if raw_max_trades is None else int(raw_max_trades)

    if not ai_daily_stop_is_enabled(config):
        decision = _no_stop(consecutive_wins, trades_today, wins_today, daily_pnl, max_trades)
        decision["reason"] = "AI daily stop disabled — continue trading"
        decision["disabled"] = True
        return decision

    if state.get("ai_daily_stop"):
        return {
            "stop_trading": True,
            "confidence": float(state.get("ai_daily_stop_confidence") or 90),
            "reason": state.get("ai_daily_stop_reason") or "AI stopped trading for today",
            "consecutive_wins": consecutive_wins,
            "trades_today": trades_today,
            "wins_today": wins_today,
            "daily_pnl": daily_pnl,
            "max_trades_ceiling": max_trades,
            "locked": True,
        }

    if trades_today == 0 or daily_pnl <= 0:
        return _no_stop(consecutive_wins, trades_today, wins_today, daily_pnl, max_trades)

    regime = str(ctx.get("regime") or "RANGING")
    vol_ratio = float(ctx.get("volume_ratio") or 1)
    trend_strength = float(ctx.get("trend_strength") or 0)
    win_rate = wins_today / trades_today if trades_today else 0

    score = 0.0
    reasons: list[str] = []

    if consecutive_wins >= 2:
        score = 68 + min(consecutive_wins - 2, 2) * 8
        reasons.append(f"{consecutive_wins} consecutive wins · ₹{daily_pnl:.0f} profit")

        if consecutive_wins >= 3:
            score += 12
            reasons.append("3-win streak — protect gains")

        if win_rate == 1.0 and trades_today >= 2:
            score += 10
            reasons.append(f"perfect day {wins_today}/{trades_today}")

        if daily_pnl >= capital * 0.012:
            score += 10
            reasons.append("daily profit target met")

        if daily_pnl >= capital * 0.02:
            score += 8
            reasons.append("strong day — lock profits")

        # Market conditions: stop sooner when edge fades
        if regime in ("RANGING", "LOW_VOLATILITY"):
            score += 8
            reasons.append("sideways market — edge fading")
        if regime == "HIGH_VOLATILITY" and consecutive_wins >= 2:
            score += 6
            reasons.append("high vol — reversal risk after wins")
        if vol_ratio < 1.25:
            score += 8
            reasons.append("volume drying up")
        if trend_strength < 0.05:
            score += 5
            reasons.append("weak trend — chop risk")

        # Keep trading only when trend + volume still strong and only 2 wins
        if (
            consecutive_wins == 2
            and regime in ("TRENDING_UP", "TRENDING_DOWN")
            and vol_ratio >= 1.45
            and trend_strength >= 0.08
            and daily_pnl < capital * 0.015
        ):
            score -= 18
            reasons.append("strong trend + volume — one more setup allowed")

    elif wins_today >= 3 and daily_pnl > 0 and win_rate >= 0.75:
        score = 78
        reasons.append(f"{wins_today}/{trades_today} wins — secure ₹{daily_pnl:.0f}")

    stop = score >= AI_DAILY_STOP_THRESHOLD
    return {
        "stop_trading": stop,
        "confidence": round(min(score, 98), 1) if stop else round(max(score, 0), 1),
        "reason": "; ".join(reasons) if reasons else "Continue — edge still present",
        "consecutive_wins": consecutive_wins,
        "trades_today": trades_today,
        "wins_today": wins_today,
        "daily_pnl": daily_pnl,
        "max_trades_ceiling": max_trades,
        "locked": False,
        "score": round(score, 1),
    }


def apply_daily_stop(
    state: dict[str, Any],
    decision: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist AI daily stop on state when triggered (no-op when desk toggle is OFF)."""
    if config is not None and not ai_daily_stop_is_enabled(config):
        return state
    if decision.get("disabled"):
        return state
    if decision.get("stop_trading") and not state.get("ai_daily_stop"):
        state["ai_daily_stop"] = True
        state["ai_daily_stop_reason"] = decision.get("reason")
        state["ai_daily_stop_confidence"] = decision.get("confidence", 0)
        state["ai_daily_stop_at"] = datetime.now(IST).isoformat()
    return state


def _no_stop(
    consecutive_wins: int,
    trades_today: int,
    wins_today: int,
    daily_pnl: float,
    max_trades: int,
) -> dict[str, Any]:
    return {
        "stop_trading": False,
        "confidence": 0,
        "reason": "Continue trading — no early-stop trigger yet",
        "consecutive_wins": consecutive_wins,
        "trades_today": trades_today,
        "wins_today": wins_today,
        "daily_pnl": daily_pnl,
        "max_trades_ceiling": max_trades,
        "locked": False,
        "score": 0,
    }
