"""Live leg placement. Imported only when the account mode is live."""

from __future__ import annotations

import asyncio
from typing import Any

from trading_shared.execution.executor import OrderExecutor
from trading_shared.schemas.order import OrderCreateRequest


def place_leg(db, user_id: int, leg: dict[str, Any]) -> dict[str, Any]:
    qty = int(leg.get("qty") or 0)
    if qty <= 0 or not leg.get("symbol"):
        return {"ok": False, "reason": "Invalid live leg"}
    payload = OrderCreateRequest(
        symbol=str(leg["symbol"]),
        symboltoken=str(leg.get("token") or "") or None,
        exchange="NFO",
        side=str(leg["side"]).upper(),
        qty=qty,
        order_type="MARKET",
        price=0,
        product="INTRADAY",
    )

    async def _send():
        return await OrderExecutor(db, user_id).place_order(payload)

    try:
        order = asyncio.run(_send())
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}
    fill = float(order.get("average_price") or order.get("price") or leg.get("ltp") or 0)
    filled_qty = int(order.get("filled_qty") or order.get("qty") or qty)
    return {
        "ok": True,
        "fill": fill,
        "filled_qty": filled_qty,
        "charges": 0.0,
        "order_id": order.get("broker_order_id") or order.get("order_id") or order.get("id"),
    }
