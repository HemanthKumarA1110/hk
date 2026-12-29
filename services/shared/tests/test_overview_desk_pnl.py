"""Tests for Overview today's desk P&L aggregation."""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

# Stub SmartApi so desk service imports succeed in local unit tests.
if "SmartApi" not in sys.modules:
    smart_api = types.ModuleType("SmartApi")
    smart_api.SmartConnect = MagicMock
    sys.modules["SmartApi"] = smart_api
    sys.modules["SmartApi.smartConnect"] = types.ModuleType("SmartApi.smartConnect")

from trading_shared.admin import desk_pnl as desk_pnl_mod
from trading_shared.admin.desk_pnl import aggregate_today_desk_pnl
from trading_shared.broker.angel_one.funds import parse_rms_funds


def test_aggregate_today_desk_pnl_sums_realized_and_unrealized(monkeypatch):
    scalp_states = {
        "nifty50": {
            "daily_pnl": 1500.0,
            "trades_today": 2,
            "wins_today": 1,
            "active_trades": [{"unrealized_pnl": 250.5}],
        },
        "banknifty": {
            "daily_pnl": -200.0,
            "trades_today": 1,
            "wins_today": 0,
            "active_trades": [],
        },
    }

    class FakeScalp:
        def __init__(self, _db, _user_id, instrument_key):
            self.instrument_key = instrument_key

        def get_state(self):
            return scalp_states[self.instrument_key]

    class FakeIntra:
        def __init__(self, *_a, **_k):
            pass

        def get_state(self):
            return {
                "daily_pnl": 100.0,
                "trades_today": 1,
                "wins_today": 1,
                "active_positions": [{"pnl": 50.0}],
                "trade_history": [],
            }

    class FakeSwing:
        def __init__(self, *_a, **_k):
            pass

        def get_state(self):
            return {
                "daily_pnl": 0.0,
                "trades_today": 0,
                "active_positions": [],
                "trade_history": [],
            }

    import trading_shared.strategies.intraday_desk.service as intra_mod
    import trading_shared.strategies.scalping_desk.service as scalp_mod
    import trading_shared.strategies.swing_desk.service as swing_mod

    monkeypatch.setattr(scalp_mod, "ScalpingDeskService", FakeScalp)
    monkeypatch.setattr(intra_mod, "IntradayDeskService", FakeIntra)
    monkeypatch.setattr(swing_mod, "SwingDeskService", FakeSwing)

    result = aggregate_today_desk_pnl(MagicMock(), 7)

    assert result["realized_pnl"] == 1400.0
    assert result["unrealized_pnl"] == 300.5
    assert result["total_pnl"] == 1700.5
    assert result["total_trades"] == 4
    assert result["wins"] == 2
    assert result["win_rate"] == 0.5
    assert result["pnl_scope"] == "today_desks"
    assert "scalping:nifty50" in result["breakdown"]


def test_parse_rms_funds_prefers_available_cash_over_net():
    raw = {
        "status": True,
        "message": "SUCCESS",
        "data": {
            "availablecash": "30606.86",
            "net": "33126.72",
            "availablemargin": "0",
        },
    }
    parsed = parse_rms_funds(raw)
    assert parsed["status"] is True
    assert parsed["data"]["availablecash"] == 30606.86


def test_parse_rms_funds_available_cash_beats_margin_alias():
    parsed = parse_rms_funds(
        {
            "success": True,
            "data": {"availableCash": "1000.5", "availableMargin": "9999"},
        }
    )
    assert parsed["data"]["availablecash"] == 1000.5
