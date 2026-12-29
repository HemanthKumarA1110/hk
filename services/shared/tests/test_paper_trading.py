"""Paper mode stays off Angel One and keeps its own book."""

from __future__ import annotations

import inspect
import json

import trading_shared.execution.paper_engine as paper_engine
from trading_shared.execution.paper_engine import PaperTradingEngine, long_pnl, performance_stats, simulate_fill
from trading_shared.execution.trading_mode import MODE_LIVE, MODE_PAPER, ModeSwitchError, TradingModeStore
from trading_shared.strategies.scalping_desk.service import ScalpingDeskService


class _Redis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value):
        self.store[key] = value
        return True

    def setex(self, key, _ttl, value):
        self.store[key] = value
        return True


def _store() -> tuple[TradingModeStore, _Redis]:
    store = TradingModeStore.__new__(TradingModeStore)
    client = _Redis()
    store.client = client
    return store, client


def test_missing_mode_defaults_to_live_without_overwrite():
    store, client = _store()
    assert store.get(1) == MODE_LIVE
    assert "trading_mode:1" not in client.store


def test_paper_mode_persists_and_blocks_switch_while_open():
    store, client = _store()
    assert store.set(1, MODE_PAPER) == MODE_PAPER
    assert store.get(1) == MODE_PAPER
    client.store["scalping:desk:1:nifty50:paper"] = json.dumps({"active_trades": [{"order_id": "PAPER-1"}]})
    try:
        store.set(1, MODE_LIVE)
        raised = False
    except ModeSwitchError:
        raised = True
    assert raised
    assert store.get(1) == MODE_PAPER


def test_paper_engine_has_no_broker_order_api():
    source = inspect.getsource(paper_engine)
    assert "place_order" not in source
    assert "placeOrder" not in source
    assert "modifyOrder" not in source
    assert "cancelOrder" not in source


def test_slippage_charges_and_stats():
    buy = simulate_fill("BUY", 100, 0.05)
    sell = simulate_fill("SELL", 110, 0.05)
    assert buy == 100.05
    assert sell == 109.95
    gross, net = long_pnl(buy, sell, 75, charges=40)
    assert gross > 0
    assert net == round(gross - 40, 2)
    stats = performance_stats(
        [
            {"status": "closed", "net_pnl": 100, "gross_pnl": 120},
            {"status": "closed", "net_pnl": -40, "gross_pnl": -20},
        ]
    )
    assert stats["total_trades"] == 2
    assert stats["win_rate"] == 50.0
    assert stats["profit_factor"] == 2.5
    assert stats["max_drawdown"] == 40


def test_paper_fill_and_close_do_not_call_executor(monkeypatch):
    calls = []

    class _Executor:
        def __init__(self, *_args, **_kwargs):
            pass

        async def place_order(self, *_args, **_kwargs):
            calls.append("place")

    monkeypatch.setattr(
        "trading_shared.strategies.scalping_desk.service.OrderExecutor",
        _Executor,
    )
    desk = ScalpingDeskService.__new__(ScalpingDeskService)
    desk.user_id = 1
    desk.db = None
    desk.instrument_key = "nifty50"
    desk.meta = {"lot_size": 75, "option_exchange": "NFO"}
    opened = desk._place_paper_buy(
        {"option_symbol": "NIFTY26DEC24000CE", "entry": 100},
        {"lots": 1, "lot_size": 75, "strategy_code": "ORB", "stoploss": 80, "target": 120, "entry": 100},
        realized=0,
    )
    assert opened["ok"] is True
    assert str(opened["order_id"]).startswith("PAPER-")
    closed = desk._close_paper_position(
        {
            "execution_mode": "paper",
            "order_id": opened["order_id"],
            "option_symbol": "NIFTY26DEC24000CE",
            "lots": 1,
            "lot_size": 75,
            "entry": opened["entry"],
            "paper_charges": opened["charges"],
            "strategy_code": "ORB",
        },
        exit_premium=110,
        reason="target_hit",
    )
    assert closed["ok"] is True
    assert closed["fill_source"] == "paper_live_price"
    assert closed["net_pnl"] != 0 or closed["gross_pnl"] != 0
    assert calls == []


def test_paper_save_does_not_clobber_live_book():
    desk = ScalpingDeskService.__new__(ScalpingDeskService)
    desk.user_id = 1
    desk.instrument_key = "nifty50"
    desk.state_key = "scalping:desk:1:nifty50:state"
    desk.redis = _Redis()
    desk.redis.store[desk.state_key] = json.dumps(
        {
            "signals": [{"id": "live-signal"}],
            "active_trades": [{"order_id": "LIVE-1"}],
            "daily_pnl": 10,
            "trading_day": "2099-01-01",
        }
    )
    desk._stream_connected = lambda: True
    desk.get_trading_mode = lambda: MODE_PAPER
    state = desk.get_state()
    assert state["active_trades"] == []
    state["active_trades"] = [{"order_id": "PAPER-9"}]
    state["signals"] = [{"id": "shared"}]
    desk._save_state(state)
    live = json.loads(desk.redis.store[desk.state_key])
    paper = json.loads(desk.redis.store["scalping:desk:1:nifty50:paper"])
    assert live["active_trades"] == [{"order_id": "LIVE-1"}]
    assert live["signals"] == [{"id": "shared"}]
    assert paper["active_trades"] == [{"order_id": "PAPER-9"}]


def test_failed_paper_fill_does_not_fall_back(monkeypatch):
    calls = []
    def _boom(*_args, **_kwargs):
        raise RuntimeError("tick missing")

    monkeypatch.setattr(PaperTradingEngine, "open_long", _boom)
    desk = ScalpingDeskService.__new__(ScalpingDeskService)
    desk.user_id = 1
    desk.db = None
    desk.instrument_key = "banknifty"
    desk.meta = {"option_exchange": "NFO"}

    def _boom(*_args, **_kwargs):
        calls.append("live")
        raise AssertionError("live order")

    monkeypatch.setattr(desk, "_place_scalping_option_buy", _boom)
    result = desk._place_paper_buy(
        {"option_symbol": "BANKNIFTY", "entry": 200},
        {"lots": 1, "lot_size": 30, "entry": 200, "stoploss": 150, "target": 250},
        realized=0,
    )
    assert result["ok"] is False
    assert calls == []
