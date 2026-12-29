from unittest.mock import AsyncMock, MagicMock

import pytest

from trading_shared.execution.executor import OrderExecutor, OrderRejectedError
from trading_shared.schemas.order import OrderCreateRequest


@pytest.mark.asyncio
async def test_place_order_uses_order_book_average_fill(monkeypatch):
    executor = OrderExecutor.__new__(OrderExecutor)
    executor.user_id = 1
    executor.db = MagicMock()
    executor.db.add = MagicMock()
    executor.db.commit = MagicMock()
    executor.db.refresh = MagicMock(side_effect=lambda row: row)
    executor.risk = MagicMock()
    executor.risk.engine.can_trade = MagicMock(return_value=(True, ""))
    executor.risk.engine.dynamic_stoploss = MagicMock(return_value=72.0)
    executor.risk.register_trade = MagicMock()
    client = MagicMock(
        place_order=AsyncMock(return_value={"message": "SUCCESS", "data": {"orderid": "OID-FILL"}}),
        get_order_book=AsyncMock(
            return_value={
                "data": [
                    {
                        "orderid": "OID-FILL",
                        "status": "complete",
                        "averageprice": "119.25",
                        "filledshares": "780",
                    }
                ]
            }
        ),
    )
    executor.session_manager = MagicMock()
    executor.session_manager.get_client_for_user = AsyncMock(return_value=client)

    async def _resolve_symbol(*_args, **_kwargs):
        return "NIFTY29SEP2623400CE", "73927", "NFO"

    monkeypatch.setattr(executor, "_resolve_symbol", _resolve_symbol)

    payload = OrderCreateRequest(
        symbol="NIFTY29SEP2623400CE",
        symboltoken="73927",
        exchange="NFO",
        side="BUY",
        qty=780,
        order_type="MARKET",
        price=121.65,
        product="INTRADAY",
    )

    result = await executor.place_order(payload, desk="scalping:nifty50", lot_size=65)
    assert result["entry"] == 119.25
    assert result["fill_price"] == 119.25
    assert result["fill_source"] == "order_book"
    assert result["price"] == 119.25


@pytest.mark.asyncio
async def test_closing_order_bypasses_allocation_gate_and_releases_exposure(monkeypatch):
    executor = OrderExecutor.__new__(OrderExecutor)
    executor.user_id = 1
    executor.db = MagicMock()
    executor.db.add = MagicMock()
    executor.db.commit = MagicMock()
    executor.db.refresh = MagicMock(side_effect=lambda row: row)
    executor.risk = MagicMock()
    executor.risk.engine.can_trade = MagicMock(return_value=(False, "Max capital allocation reached"))
    executor.risk.engine.dynamic_stoploss = MagicMock(return_value=72.0)
    executor.risk.register_trade = MagicMock()
    place_mock = AsyncMock(return_value={"message": "SUCCESS", "data": {"orderid": "OID-1"}})
    executor.session_manager = MagicMock()
    executor.session_manager.get_client_for_user = AsyncMock(
        return_value=MagicMock(place_order=place_mock)
    )

    async def _resolve_symbol(*_args, **_kwargs):
        return "NIFTY18AUG2624200PE", "12345", "NFO"

    async def _poll_order_outcome(*_args, **_kwargs):
        return {"rejected": None, "fill_price": 100.0, "fill_source": "order_book", "status": "complete"}

    monkeypatch.setattr(executor, "_resolve_symbol", _resolve_symbol)
    monkeypatch.setattr(executor, "_poll_order_outcome", _poll_order_outcome)

    payload = OrderCreateRequest(
        symbol="NIFTY18AUG2624200PE",
        symboltoken="12345",
        exchange="NFO",
        side="SELL",
        qty=585,
        order_type="MARKET",
        price=100.0,
        product="INTRADAY",
    )

    result = await executor.place_order(
        payload,
        desk="scalping:nifty50",
        lot_size=65,
        is_closing_order=True,
    )

    assert result["qty"] == 585
    assert result["fill_price"] == 100.0
    executor.risk.engine.can_trade.assert_not_called()
    executor.risk.register_trade.assert_called_once_with(0.0, -58500.0)
    place_req = place_mock.await_args.args[0]
    assert place_req.stoploss == "0"
    executor.risk.engine.dynamic_stoploss.assert_not_called()


@pytest.mark.asyncio
async def test_desk_entry_ignores_stale_allocation_gate(monkeypatch):
    executor = OrderExecutor.__new__(OrderExecutor)
    executor.user_id = 1
    executor.db = MagicMock()
    executor.db.add = MagicMock()
    executor.db.commit = MagicMock()
    executor.db.refresh = MagicMock(side_effect=lambda row: row)
    executor.risk = MagicMock()
    executor.risk.engine.can_trade = MagicMock(return_value=(False, "Max capital allocation reached"))
    executor.risk.engine.dynamic_stoploss = MagicMock(return_value=72.0)
    executor.risk.register_trade = MagicMock()
    executor.session_manager = MagicMock()
    executor.session_manager.get_client_for_user = AsyncMock(
        return_value=MagicMock(
            place_order=AsyncMock(return_value={"message": "SUCCESS", "data": {"orderid": "OID-2"}})
        )
    )

    async def _resolve_symbol(*_args, **_kwargs):
        return "NIFTY18AUG2624200PE", "12345", "NFO"

    async def _poll_order_outcome(*_args, **_kwargs):
        return {"rejected": None, "fill_price": 100.0, "fill_source": "order_book", "status": "complete"}

    monkeypatch.setattr(executor, "_resolve_symbol", _resolve_symbol)
    monkeypatch.setattr(executor, "_poll_order_outcome", _poll_order_outcome)

    payload = OrderCreateRequest(
        symbol="NIFTY18AUG2624200PE",
        symboltoken="12345",
        exchange="NFO",
        side="BUY",
        qty=585,
        order_type="MARKET",
        price=100.0,
        product="INTRADAY",
    )

    result = await executor.place_order(
        payload,
        desk="scalping:nifty50",
        lot_size=65,
    )
    assert result["qty"] == 585
    executor.risk.register_trade.assert_called_once()


@pytest.mark.asyncio
async def test_desk_entry_still_honors_daily_loss_halt(monkeypatch):
    executor = OrderExecutor.__new__(OrderExecutor)
    executor.user_id = 1
    executor.db = MagicMock()
    executor.db.add = MagicMock()
    executor.db.commit = MagicMock()
    executor.db.refresh = MagicMock(side_effect=lambda row: row)
    executor.risk = MagicMock()
    executor.risk.engine.can_trade = MagicMock(return_value=(False, "Daily max loss reached"))
    executor.risk.engine.dynamic_stoploss = MagicMock(return_value=72.0)
    executor.risk.register_trade = MagicMock()
    executor.session_manager = MagicMock()
    executor.session_manager.get_client_for_user = AsyncMock(return_value=MagicMock())

    async def _resolve_symbol(*_args, **_kwargs):
        return "NIFTY18AUG2624200PE", "12345", "NFO"

    monkeypatch.setattr(executor, "_resolve_symbol", _resolve_symbol)

    payload = OrderCreateRequest(
        symbol="NIFTY18AUG2624200PE",
        symboltoken="12345",
        exchange="NFO",
        side="BUY",
        qty=585,
        order_type="MARKET",
        price=100.0,
        product="INTRADAY",
    )

    with pytest.raises(OrderRejectedError, match="Daily max loss reached"):
        await executor.place_order(
            payload,
            desk="scalping:nifty50",
            lot_size=65,
        )

    executor.risk.engine.can_trade.assert_called_once()
    executor.risk.register_trade.assert_not_called()


@pytest.mark.asyncio
async def test_desk_hot_path_returns_after_place_without_order_book_poll(monkeypatch):
    executor = OrderExecutor.__new__(OrderExecutor)
    executor.user_id = 1
    executor.db = MagicMock()
    executor.db.add = MagicMock()
    executor.db.commit = MagicMock()
    executor.db.refresh = MagicMock(side_effect=lambda row: row)
    executor.risk = MagicMock()
    executor.risk.engine.can_trade = MagicMock(return_value=(True, ""))
    executor.risk.engine.dynamic_stoploss = MagicMock(return_value=72.0)
    executor.risk.register_trade = MagicMock()
    client = MagicMock(
        place_order=AsyncMock(return_value={"message": "SUCCESS", "data": {"orderid": "OID-FAST"}}),
        get_order_book=AsyncMock(return_value={"data": []}),
    )
    executor.session_manager = MagicMock()
    executor.session_manager.get_client_for_user = AsyncMock(return_value=client)

    async def _resolve_symbol(*_args, **_kwargs):
        return "NIFTY13OCT2622600PE", "44617", "NFO"

    monkeypatch.setattr(executor, "_resolve_symbol", _resolve_symbol)

    payload = OrderCreateRequest(
        symbol="NIFTY13OCT2622600PE",
        symboltoken="44617",
        exchange="NFO",
        side="BUY",
        qty=455,
        order_type="MARKET",
        price=151.45,
        product="INTRADAY",
    )
    result = await executor.place_order(
        payload,
        desk="scalping:nifty50",
        lot_size=65,
        wait_for_fill=False,
    )
    assert result["fill_source"] == "submitted"
    assert result["entry"] == 151.45
    client.place_order.assert_awaited()
    client.get_order_book.assert_not_called()


@pytest.mark.asyncio
async def test_resolve_symbol_uses_desk_token_without_scrip_lookup():
    executor = OrderExecutor.__new__(OrderExecutor)
    executor.scrip = MagicMock()
    client = MagicMock()
    client.search_scrip = AsyncMock()
    symbol, token, exchange = await executor._resolve_symbol(
        client, "NIFTY08DEC2625650PE", "NFO", "47893"
    )
    assert (symbol, token, exchange) == ("NIFTY08DEC2625650PE", "47893", "NFO")
    executor.scrip.ensure_loaded.assert_not_called()
    client.search_scrip.assert_not_called()
