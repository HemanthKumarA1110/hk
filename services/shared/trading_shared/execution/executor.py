"""Risk-gated order execution against Angel One."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import redis
from sqlalchemy.orm import Session

from trading_shared.broker.angel_one.exceptions import AngelOneAPIError, AngelOneAuthError
from trading_shared.broker.angel_one.schemas import (
    CancelOrderRequest,
    LTPRequest,
    ModifyOrderRequest,
    PlaceOrderRequest,
    SearchScripRequest,
)
from trading_shared.execution.qty import cap_qty_to_exchange_max, snap_qty_to_lot
from trading_shared.broker.gateway import BrokerAuthError, BrokerGateway
from trading_shared.broker.kotak_neo.exceptions import KotakNeoAPIError, KotakNeoAuthError
from trading_shared.config import get_settings
from trading_shared.market.scrip_master import ScripMasterService
from trading_shared.models.order import BrokerOrder
from trading_shared.risk.manager import RiskManager
from trading_shared.schemas.order import OrderCancelRequest as CancelPayload
from trading_shared.schemas.order import OrderCreateRequest, OrderModifyRequest

logger = logging.getLogger(__name__)


class OrderRejectedError(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class OrderExecutor:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id
        self.settings = get_settings()
        self.redis = redis.from_url(self.settings.REDIS_URL, decode_responses=True)
        self.gateway = BrokerGateway(db, self.redis)
        self.session_manager = self.gateway  # get_client_for_user / status helpers
        self.risk = RiskManager(self.settings.REDIS_URL)
        self.scrip = ScripMasterService(self.redis)

    async def place_order(
        self,
        payload: OrderCreateRequest,
        *,
        desk: str | None = None,
        lot_size: int | None = None,
        is_closing_order: bool = False,
        strategy_code: str | None = None,  # noqa: ARG002 — API parity with paper executor
        wait_for_fill: bool = True,
        fill_poll_delays: tuple[float, ...] | None = None,
    ) -> dict:
        client = await self.session_manager.get_client_for_user(self.user_id)
        symbol, token, exchange = await self._resolve_symbol(
            client, payload.symbol, payload.exchange, payload.symboltoken
        )

        entry_price = payload.price
        reference_price = payload.price if payload.price and payload.price > 0 else None
        if payload.order_type.upper() == "MARKET":
            if reference_price:
                entry_price = reference_price
            else:
                entry_price = await self._fetch_ltp(client, exchange, symbol, token)
        elif entry_price <= 0:
            entry_price = await self._fetch_ltp(client, exchange, symbol, token)

        # Closing square-offs must not attach a non-zero stoploss — Angel can treat
        # NORMAL+stoploss oddly, and exits should be plain MARKET SELL/BUY.
        if is_closing_order:
            stoploss = float(payload.stoploss or 0)
        else:
            stoploss = payload.stoploss or self.risk.engine.dynamic_stoploss(
                entry_price, payload.side, atr=entry_price * 0.005
            )
        resolved_lot = int(lot_size or self._resolve_lot_size(token, exchange) or 1)
        desk_driven = bool(desk and str(desk).strip()) or (
            str(exchange).upper() == "NFO" and resolved_lot > 1
        )
        if desk_driven:
            approved_qty = snap_qty_to_lot(payload.qty, resolved_lot)
            if approved_qty <= 0:
                raise OrderRejectedError("Quantity is not a valid lot multiple")
            if is_closing_order:
                evaluation = {
                    "approved": True,
                    "reason": "desk_close",
                    "position_size": {"qty": approved_qty},
                }
            else:
                can_trade, halt_reason = self.risk.engine.can_trade()
                # Desk already sizes from live broker cash. Stale risk-engine exposure
                # (BUY registered, Angel close not booked here) must not block entries.
                allocation_only = str(halt_reason or "").lower().startswith("max capital allocation")
                if not can_trade and not allocation_only:
                    self._persist_rejected(payload, symbol, token, exchange, stoploss, halt_reason)
                    raise OrderRejectedError(halt_reason or "Trading halted")
                evaluation = {
                    "approved": True,
                    "reason": "desk_sized",
                    "position_size": {"qty": approved_qty},
                }
        else:
            evaluation = self.risk.evaluate_trade(entry_price, stoploss, payload.side)
            if not evaluation["approved"]:
                self._persist_rejected(payload, symbol, token, exchange, stoploss, evaluation["reason"])
                raise OrderRejectedError(evaluation["reason"])

            approved_qty = min(payload.qty, evaluation["position_size"]["qty"])
            if resolved_lot > 1:
                approved_qty = snap_qty_to_lot(approved_qty, resolved_lot)
            if approved_qty <= 0:
                raise OrderRejectedError("Risk engine returned zero quantity")

        if str(exchange).upper() == "NFO":
            capped = cap_qty_to_exchange_max(approved_qty, resolved_lot)
            if capped <= 0:
                raise OrderRejectedError("Quantity is not a valid lot multiple under exchange freeze")
            if capped < approved_qty:
                logger.warning(
                    "Capped NFO qty %s -> %s (exchange freeze) symbol=%s",
                    approved_qty,
                    capped,
                    symbol,
                )
                evaluation = {
                    **evaluation,
                    "reason": f"{evaluation.get('reason') or 'sized'}; exchange_freeze_cap",
                }
            approved_qty = capped

        place_req = PlaceOrderRequest(
            variety=payload.variety,
            tradingsymbol=symbol,
            symboltoken=token,
            transactiontype=payload.side.upper(),
            exchange=exchange,
            ordertype="MARKET" if payload.order_type.upper() == "MARKET" else "LIMIT",
            producttype=self._map_product(payload.product),
            duration="DAY",
            price=str(payload.price if payload.order_type.upper() == "LIMIT" else 0),
            quantity=str(approved_qty),
            stoploss="0" if is_closing_order else str(stoploss or 0),
        )

        t_submit0 = time.perf_counter()
        try:
            response = await client.place_order(place_req)
        except (AngelOneAPIError, KotakNeoAPIError, AngelOneAuthError, KotakNeoAuthError, BrokerAuthError) as exc:
            logger.exception("Broker order failed")
            raise OrderRejectedError(str(exc)) from exc
        submit_ms = round((time.perf_counter() - t_submit0) * 1000.0, 1)

        broker_order_id = self._extract_order_id(response)
        order = BrokerOrder(
            user_id=self.user_id,
            broker_order_id=broker_order_id,
            uniqueorderid=response.get("data", {}).get("uniqueorderid") if isinstance(response.get("data"), dict) else None,
            symbol=symbol,
            symboltoken=token,
            exchange=exchange,
            side=payload.side.upper(),
            qty=approved_qty,
            price=entry_price,
            order_type=place_req.ordertype,
            product=payload.product.upper(),
            variety=payload.variety,
            status="submitted",
            stoploss=stoploss,
            risk_approved=True,
            risk_reason=evaluation.get("reason"),
            execution_mode="live",
            broker_response_json=json.dumps(response),
        )
        self.db.add(order)
        self.db.commit()
        self.db.refresh(order)

        if wait_for_fill:
            t_poll0 = time.perf_counter()
            outcome = await self._poll_order_outcome(
                client,
                str(broker_order_id or ""),
                fallback_price=entry_price,
                delays=fill_poll_delays,
            )
            poll_ms = round((time.perf_counter() - t_poll0) * 1000.0, 1)
            logger.info(
                "Order submit+poll symbol=%s order=%s submit_ms=%s poll_ms=%s wait_for_fill=1",
                symbol,
                broker_order_id,
                submit_ms,
                poll_ms,
            )
        else:
            # Desk hot path: return immediately after placeOrder.
            # Do NOT call getLTP here — that adds a second India RTT (often 100–400ms+).
            # Desk supplies a validated premium; only rescue clearly bogus placeholders.
            fill_price = float(entry_price or 0)
            fill_source = "submitted"
            if str(exchange).upper() == "NFO" and fill_price <= 1.5:
                try:
                    ltp = float(await self._fetch_ltp(client, exchange, symbol, token) or 0)
                except Exception:
                    ltp = 0.0
                if ltp > 0:
                    fill_price = ltp
                    fill_source = "ltp_post_submit"
            outcome = {
                "rejected": None,
                "fill_price": fill_price,
                "fill_source": fill_source,
                "status": "submitted",
            }
            logger.info(
                "Order submit symbol=%s order=%s submit_ms=%s wait_for_fill=0",
                symbol,
                broker_order_id,
                submit_ms,
            )
        if outcome.get("rejected"):
            order.status = "rejected"
            order.risk_reason = outcome["rejected"]
            order.broker_response_json = json.dumps(
                {"place": response, "book_reject": outcome["rejected"]},
                default=str,
            )
            self.db.commit()
            self.db.refresh(order)
            raise OrderRejectedError(outcome["rejected"])

        fill_price = float(outcome.get("fill_price") or entry_price or 0)
        if fill_price > 0 and abs(fill_price - float(order.price or 0)) > 1e-6:
            order.price = fill_price
            order.status = str(outcome.get("status") or order.status or "submitted")
            self.db.commit()
            self.db.refresh(order)
        elif outcome.get("status"):
            order.status = str(outcome["status"])
            self.db.commit()
            self.db.refresh(order)

        notional = float(order.price or entry_price) * approved_qty
        self.risk.register_trade(0.0, -notional if is_closing_order else notional)

        serialized = self._serialize_order(order, message=response.get("message", "Order placed"))
        serialized["entry"] = float(order.price or entry_price)
        serialized["fill_price"] = float(order.price or entry_price)
        serialized["fill_source"] = outcome.get("fill_source") or "reference"
        return serialized

    async def modify_order(self, payload: OrderModifyRequest) -> dict:
        client = await self.session_manager.get_client_for_user(self.user_id)
        response = await client.modify_order(
            ModifyOrderRequest(
                variety=payload.variety,
                orderid=payload.order_id,
                ordertype=payload.order_type,
                price=str(payload.price) if payload.price is not None else None,
                quantity=str(payload.qty) if payload.qty is not None else None,
                triggerprice=str(payload.trigger_price) if payload.trigger_price is not None else None,
            )
        )
        order = (
            self.db.query(BrokerOrder)
            .filter(
                BrokerOrder.user_id == self.user_id,
                BrokerOrder.broker_order_id == payload.order_id,
            )
            .first()
        )
        if order:
            order.status = "modified"
            order.broker_response_json = json.dumps(response)
            self.db.commit()
        return {"status": "modified", "response": response}

    async def cancel_order(self, payload: CancelPayload) -> dict:
        client = await self.session_manager.get_client_for_user(self.user_id)
        response = await client.cancel_order(
            CancelOrderRequest(variety=payload.variety, orderid=payload.order_id)
        )
        order = (
            self.db.query(BrokerOrder)
            .filter(
                BrokerOrder.user_id == self.user_id,
                BrokerOrder.broker_order_id == payload.order_id,
            )
            .first()
        )
        if order:
            order.status = "cancelled"
            order.broker_response_json = json.dumps(response)
            self.db.commit()
        return {"status": "cancelled", "response": response}

    async def list_orders(self, limit: int = 50) -> list[dict]:
        rows = (
            self.db.query(BrokerOrder)
            .filter(BrokerOrder.user_id == self.user_id)
            .order_by(BrokerOrder.created_at.desc())
            .limit(limit)
            .all()
        )
        return [self._serialize_order(row) for row in rows]

    async def sync_order_book(self) -> dict:
        client = await self.session_manager.get_client_for_user(self.user_id)
        book = await client.get_order_book()
        return book

    async def trade_book(self) -> list[dict]:
        client = await self.session_manager.get_client_for_user(self.user_id)
        book = await client.get_trade_book()
        trades = book.get("data") or []
        normalized = []
        for row in trades:
            normalized.append(
                {
                    "symbol": row.get("tradingsymbol") or row.get("symbol"),
                    "side": row.get("transactiontype") or row.get("side"),
                    "qty": int(float(row.get("quantity") or row.get("qty") or 0)),
                    "price": float(row.get("price") or row.get("fillprice") or 0),
                    "status": row.get("status") or "executed",
                    "timestamp": row.get("filltime") or row.get("updatetime"),
                    "order_id": row.get("orderid"),
                }
            )
        return normalized

    async def _resolve_symbol(
        self, client, raw_symbol: str, exchange: str, symboltoken: str | None = None
    ) -> tuple[str, str, str]:
        cleaned = raw_symbol.strip().upper()
        if ":" in cleaned:
            exchange, cleaned = cleaned.split(":", 1)
        cleaned = cleaned.replace(" ", "")
        token = str(symboltoken or "").strip()
        # Desk already picked the contract. Skip scrip-master load and searchScrip,
        # both of which sat on the hot path for 1s+ before placeOrder.
        if token and cleaned and exchange:
            return cleaned, token, str(exchange).upper()
        if not cleaned.endswith("-EQ") and exchange == "NSE" and not cleaned.endswith("CE") and not cleaned.endswith("PE"):
            cleaned_eq = f"{cleaned}-EQ"
        else:
            cleaned_eq = cleaned

        try:
            self.scrip.ensure_loaded()
            if symboltoken:
                inst = self.scrip.get_by_token(symboltoken)
                if inst:
                    return inst.symbol, inst.token, inst.exchange or exchange

            inst = self.scrip.get_equity_by_symbol(cleaned_eq, exchange=exchange)
            if inst:
                return inst.symbol, inst.token, inst.exchange or exchange

            matches = self.scrip.search_equity(cleaned.replace("-EQ", ""), exchange=exchange, limit=5)
            if matches:
                inst = matches[0]
                return inst.symbol, inst.token, inst.exchange or exchange
        except RuntimeError:
            logger.debug("Scrip master unavailable during symbol resolution for %s", raw_symbol)

        search = await client.search_scrip(SearchScripRequest(exchange=exchange, searchscrip=cleaned.replace("-EQ", "")))
        data = search.get("data") or []
        for row in data:
            tradingsymbol = str(row.get("tradingsymbol") or "")
            if tradingsymbol.endswith("-EQ"):
                return tradingsymbol, str(row.get("symboltoken", "")), exchange
        if data:
            row = data[0]
            return row.get("tradingsymbol", cleaned_eq), str(row.get("symboltoken", "")), exchange

        if cleaned in ("NIFTY", "BANKNIFTY"):
            inst = self.scrip.index_token(cleaned)
            if inst:
                return inst.symbol, inst.token, "NSE"

        raise AngelOneAuthError(f"Unable to resolve symbol token for {raw_symbol}")

    def _resolve_lot_size(self, token: str, exchange: str) -> int:
        try:
            self.scrip.ensure_loaded()
            inst = self.scrip.get_by_token(token) if token else None
            if inst and int(inst.lot_size or 0) > 0:
                return int(inst.lot_size)
        except Exception:
            logger.debug("Lot size lookup failed token=%s exchange=%s", token, exchange, exc_info=True)
        return 1

    async def _fetch_ltp(self, client, exchange: str, symbol: str, token: str) -> float:
        from trading_shared.market.index_quotes import extract_ltp_from_response

        response = await client.get_ltp(LTPRequest(exchange=exchange, tradingsymbol=symbol, symboltoken=token))
        ltp = extract_ltp_from_response(response, token)
        if ltp is not None and ltp > 0:
            return ltp
        message = response.get("message") if isinstance(response, dict) else None
        raise AngelOneAPIError(message or "Unable to fetch LTP for risk evaluation")

    def _persist_rejected(
        self,
        payload: OrderCreateRequest,
        symbol: str,
        token: str,
        exchange: str,
        stoploss: float,
        reason: str,
    ) -> BrokerOrder:
        order = BrokerOrder(
            user_id=self.user_id,
            symbol=symbol,
            symboltoken=token,
            exchange=exchange,
            side=payload.side.upper(),
            qty=payload.qty,
            price=payload.price,
            order_type=payload.order_type.upper(),
            product=payload.product.upper(),
            variety=payload.variety,
            status="rejected_by_risk",
            stoploss=stoploss,
            risk_approved=False,
            risk_reason=reason,
        )
        self.db.add(order)
        self.db.commit()
        self.db.refresh(order)
        return order

    async def _poll_order_rejection(self, client, broker_order_id: str) -> str | None:
        """Backward-compatible wrapper — prefer `_poll_order_outcome` for fills."""
        outcome = await self._poll_order_outcome(client, broker_order_id, fallback_price=0.0)
        return outcome.get("rejected")

    async def _poll_order_outcome(
        self,
        client,
        broker_order_id: str,
        *,
        fallback_price: float,
        delays: tuple[float, ...] | None = None,
    ) -> dict[str, Any]:
        """Poll order book for rejection or average fill price (Angel / Kotak-shaped rows)."""
        if not broker_order_id:
            return {"rejected": None, "fill_price": float(fallback_price or 0), "fill_source": "reference", "status": ""}

        last_avg = 0.0
        last_status = ""
        # placeOrder has already reached Angel. Desk passes a short schedule so
        # the fill average is booked without a multi-second wait.
        schedule = delays if delays is not None else (0.0, 0.12, 0.25)
        for delay in schedule:
            if delay > 0:
                await asyncio.sleep(delay)
            try:
                book = await client.get_order_book()
            except Exception:
                logger.debug("Order-book poll failed for %s", broker_order_id, exc_info=True)
                continue
            rows = book.get("data") if isinstance(book, dict) else book
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                oid = str(row.get("orderid") or row.get("order_id") or "")
                if oid != broker_order_id:
                    continue
                status = str(row.get("status") or "").lower()
                last_status = status
                text = str(row.get("text") or row.get("rejectionreason") or "").strip()
                if "reject" in status:
                    return {
                        "rejected": text or f"Broker order {broker_order_id} rejected",
                        "fill_price": float(fallback_price or 0),
                        "fill_source": "rejected",
                        "status": status,
                    }
                avg = self._row_avg_price(row)
                if avg > 0:
                    last_avg = avg
                filled = self._row_filled_qty(row)
                if status in {"complete", "filled", "executed"} and avg > 0:
                    return {
                        "rejected": None,
                        "fill_price": avg,
                        "fill_source": "order_book",
                        "status": status,
                        "filled_qty": filled,
                    }
                if status in {"open", "trigger pending", "pending"} and avg > 0 and filled > 0:
                    # Partial fill — keep polling but remember avg so far.
                    continue
                if status in {"complete", "filled", "executed", "open", "trigger pending", "pending"} and avg <= 0:
                    return {
                        "rejected": None,
                        "fill_price": float(fallback_price or 0),
                        "fill_source": "reference",
                        "status": status,
                    }
        fill = last_avg if last_avg > 0 else float(fallback_price or 0)
        return {
            "rejected": None,
            "fill_price": fill,
            "fill_source": "order_book" if last_avg > 0 else "reference",
            "status": last_status or "submitted",
        }

    @staticmethod
    def _row_avg_price(row: dict) -> float:
        for key in ("averageprice", "avgprice", "avgPrice", "average_price", "fillprice", "price"):
            raw = row.get(key)
            if raw is None or raw == "":
                continue
            try:
                val = float(raw)
            except (TypeError, ValueError):
                continue
            if val > 0:
                return val
        return 0.0

    @staticmethod
    def _row_filled_qty(row: dict) -> int:
        for key in ("filledshares", "filledquantity", "filled_qty", "fillsize", "quantity"):
            raw = row.get(key)
            if raw is None or raw == "":
                continue
            try:
                return int(float(raw))
            except (TypeError, ValueError):
                continue
        return 0

    @staticmethod
    def _map_product(product: str) -> str:
        mapping = {
            "INTRADAY": "INTRADAY",
            "DELIVERY": "DELIVERY",
            "MARGIN": "MARGIN",
            "CNC": "DELIVERY",
            "MIS": "INTRADAY",
            # Angel NRML / overnight F&O
            "CARRYFORWARD": "CARRYFORWARD",
            "NRML": "CARRYFORWARD",
        }
        return mapping.get(product.upper(), "INTRADAY")

    @staticmethod
    def _extract_order_id(response: dict) -> str | None:
        data = response.get("data")
        if isinstance(data, dict):
            return str(data.get("orderid") or data.get("order_id") or "")
        if data:
            return str(data)
        return None

    @staticmethod
    def _serialize_order(order: BrokerOrder, message: str | None = None) -> dict:
        return {
            "id": order.id,
            "broker_order_id": order.broker_order_id,
            "symbol": order.symbol,
            "side": order.side,
            "qty": order.qty,
            "price": order.price,
            "order_type": order.order_type,
            "product": order.product,
            "status": order.status,
            "message": message,
            "risk_approved": order.risk_approved,
            "risk_reason": order.risk_reason,
            "execution_mode": order.execution_mode,
            "created_at": order.created_at.isoformat() if order.created_at else None,
        }
