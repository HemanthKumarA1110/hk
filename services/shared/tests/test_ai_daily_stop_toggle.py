"""AI daily stop desk toggle — ON vs OFF behavior."""

from __future__ import annotations

import sys
from types import ModuleType

# Parent package imports Angel One client; stub SmartApi for local unit tests.
if "SmartApi" not in sys.modules:
    _smart = ModuleType("SmartApi")
    _smart.SmartConnect = object  # type: ignore[attr-defined]
    sys.modules["SmartApi"] = _smart

from datetime import datetime
from zoneinfo import ZoneInfo

from trading_shared.strategies.scalping_desk.daily_stop import (
    apply_daily_stop,
    evaluate_ai_daily_stop,
    maybe_reset_daily_state,
    today_trade_history,
    trading_day_key,
)
from trading_shared.strategies.scalping_desk.guards import guard_status
from trading_shared.strategies.scalping_desk.strategy_catalog import normalize_desk_config

_IST = ZoneInfo("Asia/Kolkata")
_IN_BATTLE = datetime(2026, 7, 9, 10, 0, tzinfo=_IST)


def _winning_state() -> dict:
    return {
        "trades_today": 2,
        "wins_today": 2,
        "consecutive_wins": 2,
        "daily_pnl": 2500.0,
        "ai_daily_stop": False,
        "active_trades": [],
        "stream_connected": True,
    }


def _base_config(**overrides) -> dict:
    cfg = {
        "capital": 100_000,
        "max_trades_per_day": 8,
        "max_loss_per_day": 5000,
        "auto_trading_enabled": True,
        "ai_daily_stop_enabled": True,
    }
    cfg.update(overrides)
    return cfg


def test_evaluate_stops_when_enabled_after_two_wins():
    state = _winning_state()
    decision = evaluate_ai_daily_stop(
        state,
        _base_config(ai_daily_stop_enabled=True),
        {"regime": "RANGING", "volume_ratio": 0.9, "trend_strength": 0.01},
    )
    assert decision["stop_trading"] is True
    assert decision.get("disabled") is not True


def test_evaluate_does_not_stop_when_disabled():
    state = _winning_state()
    # Even with locked prior state, disabled toggle must allow trading.
    state["ai_daily_stop"] = True
    state["ai_daily_stop_reason"] = "2 consecutive wins"
    decision = evaluate_ai_daily_stop(
        state,
        _base_config(ai_daily_stop_enabled=False),
        {"regime": "RANGING", "volume_ratio": 0.9, "trend_strength": 0.01},
    )
    assert decision["stop_trading"] is False
    assert decision.get("disabled") is True


def test_apply_daily_stop_skips_when_disabled():
    state = _winning_state()
    decision = {"stop_trading": True, "reason": "forced", "confidence": 90}
    apply_daily_stop(state, decision, _base_config(ai_daily_stop_enabled=False))
    assert state.get("ai_daily_stop") is False


def test_guards_ignore_stop_when_toggle_off():
    state = _winning_state()
    state["ai_daily_stop"] = True
    cfg = _base_config(ai_daily_stop_enabled=False)
    guards = guard_status(
        state,
        cfg,
        daily_stop={"stop_trading": True, "reason": "2 consecutive wins"},
        now=_IN_BATTLE,
    )
    assert guards["ai_daily_stop"] is False
    assert guards["ai_daily_stop_enabled"] is False
    assert guards["can_enter"] is True


def test_guards_block_when_toggle_on():
    state = _winning_state()
    state["ai_daily_stop"] = True
    cfg = _base_config(ai_daily_stop_enabled=True)
    guards = guard_status(
        state,
        cfg,
        daily_stop={"stop_trading": True, "reason": "2 consecutive wins"},
        now=_IN_BATTLE,
    )
    assert guards["ai_daily_stop"] is True
    assert guards["can_enter"] is False


def test_normalize_defaults_ai_daily_stop_enabled_on():
    cfg = normalize_desk_config({"capital": 50_000}, "nifty50")
    assert cfg.get("ai_daily_stop_enabled") is True


def test_default_config_includes_toggle_on():
    from trading_shared.strategies.scalping_desk.service import default_config

    cfg = default_config("banknifty")
    assert cfg["ai_daily_stop_enabled"] is True


def test_day_rollover_clears_trade_history():
    state = {
        "trading_day": "2020-01-01",
        "trade_history": [{"option_symbol": "OLD", "pnl": 1, "trading_day": "2020-01-01"}],
        "trades_today": 1,
        "daily_pnl": 1,
    }
    reset = maybe_reset_daily_state(state)
    assert reset["trading_day"] == trading_day_key()
    assert reset["trade_history"] == []
    assert reset["trades_today"] == 0


def test_today_trade_history_filters_prior_days():
    today = trading_day_key()
    state = {
        "trade_history": [
            {"option_symbol": "OLD", "trading_day": "2020-01-01", "pnl": 1},
            {"option_symbol": "TODAY", "trading_day": today, "pnl": 2},
            {"option_symbol": "LEGACY_NO_DAY", "pnl": 3},
        ]
    }
    rows = today_trade_history(state)
    assert [r["option_symbol"] for r in rows] == ["TODAY"]
