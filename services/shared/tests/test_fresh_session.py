"""Fresh auto-trade session: prior count/capital-guard history must be ignored."""

from __future__ import annotations

import json
import sys
from types import ModuleType
from unittest.mock import MagicMock

if "SmartApi" not in sys.modules:
    _smart = ModuleType("SmartApi")
    _smart.SmartConnect = object  # type: ignore[attr-defined]
    sys.modules["SmartApi"] = _smart

from trading_shared.strategies.scalping_desk.daily_stop import (
    apply_fresh_session,
    trading_day_key,
)
from trading_shared.strategies.scalping_desk.guards import guard_status
from trading_shared.strategies.scalping_desk.service import ScalpingDeskService


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def setex(self, key, _ttl, value):
        self.store[key] = str(value)
        return True

    def set(self, key, value, nx=False, ex=None):
        self.store[key] = str(value)
        return True

    def get(self, key):
        return self.store.get(key)

    def delete(self, *keys):
        for key in keys:
            self.store.pop(key, None)
        return len(keys)

    def scan_iter(self, match=None):
        prefix = str(match or "").removesuffix("*")
        return [k for k in list(self.store) if k.startswith(prefix)]


def _dirty_state() -> dict:
    return {
        "trading_day": trading_day_key(),
        "daily_pnl": -15444.0,
        "trades_today": 3,
        "wins_today": 0,
        "consecutive_wins": 0,
        "consecutive_losses": 3,
        "ai_daily_stop": True,
        "ai_daily_stop_reason": "locked",
        "last_trade_at": "2026-10-22T04:42:09+00:00",
        "session_start_capital": 93028.27,
        "broker_cash_cached": 78961.71,
        "trade_history": [{"option_symbol": "BANKNIFTY27OCT2654600PE", "pnl": -15444.0}],
        "active_trades": [],
    }


def _config() -> dict:
    return {
        "capital": 78961.71,
        "max_loss_per_day": 5000,
        "max_trades_per_day": 3,
        "auto_trading_enabled": True,
        "ai_daily_stop_enabled": True,
        "battle_session_enabled": False,
    }


def test_apply_fresh_session_zeroes_guard_counters_and_archives():
    state = _dirty_state()
    summary = apply_fresh_session(state)
    assert state["daily_pnl"] == 0
    assert state["trades_today"] == 0
    assert state["wins_today"] == 0
    assert state["consecutive_losses"] == 0
    assert state["ai_daily_stop"] is False
    assert state["last_trade_at"] is None
    assert state["session_start_capital"] is None
    assert "broker_cash_cached" not in state
    assert state["trade_history"] == []
    assert len(state["archived_trade_history"]) == 1
    assert summary["before"]["daily_pnl"] == -15444.0
    assert summary["session_epoch"] == 1


def test_guards_blocked_before_refresh_and_clear_after():
    state = _dirty_state()
    blocked = guard_status(state, _config())
    assert blocked["loss_breached"] is True
    assert blocked["trades_capped"] is True

    apply_fresh_session(state)
    state["stream_connected"] = True
    cleared = guard_status(state, _config())
    assert cleared["loss_breached"] is False
    assert cleared["trades_capped"] is False
    assert cleared["ai_daily_stop"] is False
    assert cleared["gap_ok"] is True


def _service(fake: _FakeRedis, state: dict) -> ScalpingDeskService:
    svc = ScalpingDeskService.__new__(ScalpingDeskService)
    svc.db = MagicMock()
    svc.user_id = 1
    svc.instrument_key = "banknifty"
    svc.meta = {"lot_size": 30}
    svc.settings = MagicMock()
    svc.redis = fake
    svc.config_key, svc.state_key = "cfg", "state"
    fake.setex("state", 60, json.dumps(state))
    return svc


def test_refresh_auto_session_clears_cooldowns():
    fake = _FakeRedis()
    svc = _service(fake, _dirty_state())
    fake.setex("scalping:entry_cooldown:1:banknifty", 60, "1")
    fake.setex("scalping:same_strike:1:banknifty:54600PE", 60, "54600PE")
    result = svc.refresh_auto_session()
    assert result["ok"] is True
    assert fake.get("scalping:entry_cooldown:1:banknifty") is None
    assert fake.get("scalping:same_strike:1:banknifty:54600PE") is None
    saved = json.loads(fake.get("state"))
    assert saved["trades_today"] == 0
    assert saved["daily_pnl"] == 0


def test_refresh_auto_session_blocked_with_open_trade():
    fake = _FakeRedis()
    state = _dirty_state()
    state["active_trades"] = [{"option_symbol": "BANKNIFTY27OCT2654600PE"}]
    svc = _service(fake, state)
    result = svc.refresh_auto_session()
    assert result["ok"] is False
    saved = json.loads(fake.get("state"))
    assert saved["trades_today"] == 3
