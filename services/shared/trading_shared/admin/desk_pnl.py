"""Aggregate today's realized + unrealized P&L across trading desks."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from trading_shared.strategies.scalping_desk.constants import INSTRUMENTS


def _sum_unrealized(rows: list[dict[str, Any]] | None, *keys: str) -> float:
    total = 0.0
    for row in rows or []:
        for key in keys:
            val = row.get(key)
            if val is None or val == "":
                continue
            try:
                total += float(val)
                break
            except (TypeError, ValueError):
                continue
    return total


def aggregate_today_desk_pnl(db: Session, user_id: int) -> dict[str, Any]:
    """Today's desk P&L for Overview: realized daily_pnl + open unrealized.

    Covers scalping (per instrument), intraday, and swing desks for this user.
    Does not include seed trade_journal_entries or all-time history.
    """
    # Lazy imports keep unit tests free of SmartApi / broker SDK deps.
    from trading_shared.strategies.intraday_desk.service import IntradayDeskService
    from trading_shared.strategies.scalping_desk.service import ScalpingDeskService
    from trading_shared.strategies.swing_desk.service import SwingDeskService

    breakdown: dict[str, dict[str, float | int]] = {}
    realized = 0.0
    unrealized = 0.0
    trades_today = 0
    wins_today = 0

    for instrument_key in INSTRUMENTS:
        state = ScalpingDeskService(db, user_id, instrument_key).get_state()
        day_realized = float(state.get("daily_pnl") or 0)
        day_unrealized = _sum_unrealized(state.get("active_trades"), "unrealized_pnl", "pnl")
        trades = int(state.get("trades_today") or 0)
        wins = int(state.get("wins_today") or 0)
        label = f"scalping:{instrument_key}"
        breakdown[label] = {
            "realized": round(day_realized, 2),
            "unrealized": round(day_unrealized, 2),
            "total": round(day_realized + day_unrealized, 2),
            "trades": trades,
            "wins": wins,
        }
        realized += day_realized
        unrealized += day_unrealized
        trades_today += trades
        wins_today += wins

    for label, service in (
        ("intraday", IntradayDeskService(db, user_id)),
        ("swing", SwingDeskService(db, user_id)),
    ):
        state = service.get_state()
        day_realized = float(state.get("daily_pnl") or 0)
        open_rows = state.get("active_positions") or []
        day_unrealized = _sum_unrealized(open_rows, "unrealized_pnl", "pnl", "mtm")
        trades = int(state.get("trades_today") or 0)
        wins = int(state.get("wins_today") or 0)
        if not wins and trades:
            history = state.get("trade_history") or []
            wins = sum(1 for t in history if float(t.get("pnl") or 0) > 0)
        breakdown[label] = {
            "realized": round(day_realized, 2),
            "unrealized": round(day_unrealized, 2),
            "total": round(day_realized + day_unrealized, 2),
            "trades": trades,
            "wins": wins,
        }
        realized += day_realized
        unrealized += day_unrealized
        trades_today += trades
        wins_today += wins

    total_pnl = round(realized + unrealized, 2)
    win_rate = round(wins_today / trades_today, 4) if trades_today else 0.0

    return {
        "total_pnl": total_pnl,
        "realized_pnl": round(realized, 2),
        "unrealized_pnl": round(unrealized, 2),
        "win_rate": win_rate,
        "total_trades": trades_today,
        "wins": wins_today,
        "pnl_scope": "today_desks",
        "pnl_definition": (
            "Today's realized + unrealized P&L across scalping, intraday, and swing desks"
        ),
        "breakdown": breakdown,
    }
