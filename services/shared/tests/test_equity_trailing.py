"""Equity trailing and paper books for swing and intraday."""

from __future__ import annotations

import json

from trading_shared.execution.paper_engine import PaperTradingEngine, short_pnl, simulate_fill
from trading_shared.execution.trading_mode import MODE_LIVE, MODE_PAPER, ModeSwitchError, TradingModeStore
from trading_shared.strategies.equity_trailing import update_equity_trail
from trading_shared.strategies.intraday_desk.service import default_desk_config as intraday_defaults
from trading_shared.strategies.swing_desk.config import merge_desk_config


class _Redis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value):
        self.store[key] = value
        return True


def _long(**extra):
    row = {"side": "BUY", "entry": 100.0, "entry_price": 100.0, "stoploss": 98.0, "initial_stop": 98.0}
    row.update(extra)
    return row


def test_defaults_leave_trailing_off():
    assert intraday_defaults()["dynamic_trailing_enabled"] is False
    assert merge_desk_config(None)["dynamic_trailing_enabled"] is False
    assert merge_desk_config({"dynamic_trailing_enabled": True})["dynamic_trailing_enabled"] is True


def test_long_trail_activates_and_never_loosens():
    cfg = {"activation_pct": 10, "profit_lock_pct": 0, "trail_pct": 8, "initial_sl_pct": 10, "momentum_tightening": False}
    first = update_equity_trail(_long(), price=100, high=101, low=99, open_price=100, config=cfg)
    assert first["exit"] is False
    assert first["trade"]["dynamic_sl"] == 98.0
    raised = update_equity_trail(first["trade"], price=112, high=112, low=110, open_price=111, config=cfg)
    assert raised["trade"]["trailing_active"] is True
    assert raised["trade"]["dynamic_sl"] >= 100.0
    held = raised["trade"]["dynamic_sl"]
    later = update_equity_trail(raised["trade"], price=108, high=109, low=107, open_price=108, config=cfg)
    assert later["trade"]["dynamic_sl"] == held


def test_long_exits_on_the_stop_already_in_force():
    cfg = {"activation_pct": 1, "trail_pct": 5, "initial_sl_pct": 10, "momentum_tightening": False}
    opened = update_equity_trail(_long(), price=100, high=100, low=99.5, open_price=100, config=cfg)
    hit = update_equity_trail(opened["trade"], price=97, high=99, low=97, open_price=98.5, config=cfg)
    assert hit["exit"] is True
    assert hit["reason"] == "dynamic_trail_sl"
    assert hit["fill"] == 98.0


def test_short_trail_only_moves_down():
    cfg = {"activation_pct": 5, "trail_pct": 4, "initial_sl_pct": 10, "momentum_tightening": False, "profit_lock_pct": 0}
    pos = {"side": "SELL", "entry": 100.0, "stoploss": 103.0, "initial_stoploss": 103.0}
    opened = update_equity_trail(pos, price=100, high=101, low=99, open_price=100, config=cfg)
    moved = update_equity_trail(opened["trade"], price=94, high=95, low=93, open_price=94, config=cfg)
    assert moved["trade"]["dynamic_sl"] <= 100.0
    stop = moved["trade"]["dynamic_sl"]
    bounced = update_equity_trail(moved["trade"], price=96, high=96.5, low=95, open_price=96, config=cfg)
    assert bounced["trade"]["dynamic_sl"] == stop


def test_stale_bar_does_not_move_the_stop():
    opened = update_equity_trail(_long(), price=100, high=100, low=99, config={"initial_sl_pct": 10})
    stale = update_equity_trail(opened["trade"], price=120, high=120, low=119, config={"initial_sl_pct": 10}, stale=True)
    assert stale["exit"] is False
    assert stale["trade"]["dynamic_sl"] == opened["trade"]["dynamic_sl"]


def test_paper_short_round_trip_stays_off_the_broker():
    engine = PaperTradingEngine(None, 1)
    opened = engine.open_short(
        instrument="intraday",
        strategy_name="INTRA-ORB",
        symbol="SBIN-EQ",
        exchange="NSE",
        quantity=10,
        mark=100,
        stop_loss=103,
        target=94,
    )
    assert opened["order_id"].startswith("PAPER-")
    assert opened["entry"] == simulate_fill("SELL", 100, 0.05)
    closed = engine.close_short(
        order_id=opened["order_id"],
        instrument="intraday",
        strategy_name="INTRA-ORB",
        symbol="SBIN-EQ",
        quantity=10,
        entry=opened["entry"],
        mark=96,
        entry_charges=opened["charges"],
        reason="dynamic_trail_sl",
    )
    gross, net = short_pnl(opened["entry"], closed["exit"], 10, closed["charges"])
    assert closed["net_pnl"] == net
    assert gross == closed["gross_pnl"]


def test_paper_swing_position_blocks_mode_switch():
    store = TradingModeStore.__new__(TradingModeStore)
    client = _Redis()
    store.client = client
    client.store["trading_mode:1"] = MODE_PAPER
    client.store["swing_desk:state:1:paper"] = json.dumps({"active_positions": [{"symbol": "SBIN-EQ"}]})
    try:
        store.set(1, MODE_LIVE)
        raised = False
    except ModeSwitchError:
        raised = True
    assert raised
    assert store.get(1) == MODE_PAPER
