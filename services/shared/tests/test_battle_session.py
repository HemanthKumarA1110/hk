"""Tests for fixed battle session windows."""

from __future__ import annotations

from trading_shared.strategies.scalping_desk.battle_tested_scalp import (
    evaluate_battle_session,
    in_battle_session,
    precompute_battle_session_mask,
)
from zoneinfo import ZoneInfo
import pandas as pd


def test_in_battle_session_morning_window():
    assert in_battle_session("2026-07-09T09:25:00+05:30") is True


def test_in_battle_session_afternoon_window():
    assert in_battle_session("2026-07-09T14:00:00+05:30") is True


def test_in_battle_session_outside_windows():
    assert in_battle_session("2026-07-09T11:30:00+05:30") is False
    assert in_battle_session("2026-07-09T09:15:00+05:30") is False


def test_full_session_when_battle_windows_disabled():
    midday = "2026-07-09T11:30:00+05:30"
    assert in_battle_session(midday) is False
    assert in_battle_session(midday, battle_session_enabled=False) is True
    assert in_battle_session("2026-07-09T14:50:00+05:30", battle_session_enabled=False) is True
    assert in_battle_session("2026-07-09T15:00:00+05:30", battle_session_enabled=False) is False
    assert in_battle_session("2026-07-09T09:15:00+05:30", battle_session_enabled=False) is False


def test_evaluate_full_session_mode():
    result = evaluate_battle_session("2026-07-09T11:30:00+05:30", battle_session_enabled=False)
    assert result["session_ok"] is True
    assert result["mode"] == "full_session"
    assert result["active_window"] == "09:20–15:00"


def test_in_battle_session_uses_wall_clock_when_bar_is_stale():
    stale = "2026-07-10T12:06:00+05:30"
    assert in_battle_session(stale) is False
    # Afternoon window should still open when the cached bar timestamp is stale.
    from unittest.mock import patch
    from datetime import datetime

    afternoon = datetime(2026, 7, 10, 14, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    with patch("trading_shared.strategies.scalping_desk.battle_tested_scalp.datetime") as mock_dt:
        mock_dt.now.return_value = afternoon
        assert in_battle_session(stale) is True


def test_precompute_battle_session_mask_ignores_wall_clock():
    df = pd.DataFrame({"timestamp": ["2026-06-01T09:25:00+05:30", "2026-06-01T11:00:00+05:30"]})
    mask = precompute_battle_session_mask(df, "nifty50")
    assert mask == [True, False]


def test_in_battle_session_weekend():
    assert in_battle_session("2026-07-11T10:00:00+05:30") is False


def test_guards_full_session_allows_midday_when_battle_off():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from trading_shared.strategies.scalping_desk.guards import guard_status

    ist = ZoneInfo("Asia/Kolkata")
    midday = datetime(2026, 7, 9, 11, 45, tzinfo=ist)
    state = {
        "trades_today": 0,
        "daily_pnl": 0,
        "stream_connected": True,
        "active_trades": [],
    }
    cfg = {
        "auto_trading_enabled": True,
        "max_trades_per_day": 8,
        "max_loss_per_day": 5000,
        "battle_session_enabled": True,
        "ai_daily_stop_enabled": False,
    }
    blocked = guard_status(state, cfg, now=midday)
    assert blocked["can_enter"] is False
    assert blocked["session_ok"] is False

    cfg["battle_session_enabled"] = False
    allowed = guard_status(state, cfg, now=midday)
    assert allowed["can_enter"] is True
    assert allowed["session_ok"] is True

    after_three = guard_status(state, cfg, now=datetime(2026, 7, 9, 15, 0, tzinfo=ist))
    assert after_three["can_enter"] is False


def test_evaluate_battle_session_structure():
    result = evaluate_battle_session("2026-07-09T10:00:00+05:30", instrument_key="banknifty")
    assert result["session_ok"] is True
    assert result["mode"] == "battle_windows"
    assert result["active_window"] == "09:20–10:30"


def test_precompute_battle_session_mask():
    df = pd.DataFrame(
        {
            "timestamp": [
                "2026-07-09T09:25:00+05:30",
                "2026-07-09T11:00:00+05:30",
                "2026-07-09T13:45:00+05:30",
            ]
        }
    )
    mask = precompute_battle_session_mask(df, "nifty50")
    assert mask == [True, False, True]
