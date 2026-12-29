"""Desk entry/close must book Angel's average fill, not the pre-order quote.

2026-12-02 NIFTY 25650PE: desk booked entry 201.65 / exit 211.85 (+3978) while
Angel filled 209.01 / 206.30 (-1056.90). Polling the order book after placeOrder
does not delay the exchange fill; the poll stops on the first complete row.
"""

from __future__ import annotations

import sys
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest

if "SmartApi" not in sys.modules:
    _smart = ModuleType("SmartApi")
    _smart.SmartConnect = object  # type: ignore[attr-defined]
    sys.modules["SmartApi"] = _smart

from trading_shared.strategies.scalping_desk.service import ScalpingDeskService


def _service() -> ScalpingDeskService:
    svc = ScalpingDeskService.__new__(ScalpingDeskService)
    svc.user_id = 1
    svc.instrument_key = "banknifty"
    svc.db = MagicMock()
    svc.settings = MagicMock()
    svc.settings.SCALPING_PLACE_ORDER_TIMEOUT_SEC = 8.0
    svc.meta = {"option_exchange": "NFO", "underlying": "BANKNIFTY"}
    return svc


@pytest.mark.asyncio
async def test_buy_chunk_waits_for_broker_fill():
    svc = _service()
    executor = MagicMock()
    executor.place_order = AsyncMock(
        return_value={
            "broker_order_id": "OID-BUY",
            "id": 1,
            "qty": 240,
            "fill_price": 376.12,
            "entry": 376.12,
            "fill_source": "order_book",
        }
    )
    signal = {
        "option_symbol": "BANKNIFTY27OCT2654600PE",
        "option_token": "49428",
        "entry": 363.85,
        "stoploss": 310.07,
        "strategy_code": "SCALP-BT-003",
    }
    placed = await svc._place_buy_chunk(
        executor, signal, "BANKNIFTY27OCT2654600PE", 240, 30
    )
    assert placed["ok"] is True
    assert placed["entry"] == 376.12
    assert placed["fill_source"] == "order_book"
    assert executor.place_order.await_args.kwargs["wait_for_fill"] is True


@pytest.mark.asyncio
async def test_close_waits_for_broker_fill_and_books_actual_exit(monkeypatch):
    svc = _service()
    svc._resolve_option_lot_size = MagicMock(return_value=30)  # type: ignore[method-assign]
    svc._fetch_position_book = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "data": [
                {
                    "tradingsymbol": "BANKNIFTY27OCT2654600PE",
                    "netqty": 240,
                    "producttype": "INTRADAY",
                }
            ]
        }
    )
    svc._live_close_qty = AsyncMock(return_value=240)  # type: ignore[method-assign]

    executor = MagicMock()
    executor.place_order = AsyncMock(
        return_value={
            "broker_order_id": "OID-SELL",
            "id": 2,
            "qty": 240,
            "fill_price": 311.77,
            "entry": 311.77,
            "fill_source": "order_book",
        }
    )
    monkeypatch.setattr(
        "trading_shared.strategies.scalping_desk.service.OrderExecutor",
        MagicMock(return_value=executor),
    )
    trade = {
        "execution_mode": "live",
        "option_symbol": "BANKNIFTY27OCT2654600PE",
        "option_token": "49428",
        "entry": 376.12,
        "product": "INTRADAY",
    }
    result = await svc._close_scalping_option_position(
        trade, exit_premium=319.2, reason="time_exit"
    )
    assert result["ok"] is True
    assert result["exit"] == 311.77
    assert result["fill_source"] == "order_book"
    assert executor.place_order.await_args.kwargs["wait_for_fill"] is True
    # Book from the first getPosition must be reused for qty sizing.
    assert "book" in svc._live_close_qty.await_args.kwargs
