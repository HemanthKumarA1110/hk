"""Kotak Neo Trade API client (v2 TOTP + MPIN).

Uses the official ``neo_api_client`` SDK when installed; otherwise raises a clear
auth error so operators know to add the dependency.
"""

from __future__ import annotations

import logging
from typing import Any

import pyotp

from trading_shared.broker.angel_one.schemas import (
    CancelOrderRequest,
    CandleRequest,
    LTPRequest,
    ModifyOrderRequest,
    PlaceOrderRequest,
)
from trading_shared.broker.kotak_neo.exceptions import KotakNeoAPIError, KotakNeoAuthError

logger = logging.getLogger(__name__)


def _import_neo_api():
    try:
        from neo_api_client import NeoAPI  # type: ignore

        return NeoAPI
    except Exception as exc:  # pragma: no cover - optional dep
        raise KotakNeoAuthError(
            "Kotak Neo SDK is not installed. Add "
            '`pip install "git+https://github.com/Kotak-Neo/Kotak-neo-api-v2.git@v2.0.2#egg=neo_api_client"` '
            "to this service image (auth, order, market-data, backtesting, celery, strategy, portfolio)."
        ) from exc


def _exchange_segment(exchange: str) -> str:
    ex = str(exchange or "NSE").upper()
    return {
        "NSE": "nse_cm",
        "BSE": "bse_cm",
        "NFO": "nse_fo",
        "BFO": "bse_fo",
        "MCX": "mcx_fo",
        "CDS": "cde_fo",
    }.get(ex, "nse_cm")


def _order_type(order_type: str) -> str:
    raw = str(order_type or "MARKET").upper()
    return {
        "MARKET": "MKT",
        "MKT": "MKT",
        "LIMIT": "L",
        "L": "L",
        "SL": "SL",
        "STOPLOSS": "SL",
        "SL-M": "SL-M",
        "STOPLOSS_MARKET": "SL-M",
    }.get(raw, "L")


def _product(product: str, exchange: str) -> str:
    raw = str(product or "INTRADAY").upper()
    mapped = {
        "INTRADAY": "MIS",
        "MIS": "MIS",
        "DELIVERY": "CNC",
        "CNC": "CNC",
        "CARRYFORWARD": "NRML",
        "NRML": "NRML",
        "MARGIN": "NRML",
    }.get(raw, "MIS")
    if str(exchange).upper() in ("NFO", "BFO", "MCX", "CDS") and mapped == "CNC":
        return "NRML"
    return mapped


def _side(side: str) -> str:
    return "B" if str(side or "").upper().startswith("B") else "S"


class KotakNeoClient:
    """Thin wrapper around NeoAPI with Angel-shaped method names for OrderExecutor."""

    def __init__(
        self,
        *,
        consumer_key: str,
        ucc: str,
        mobile_number: str,
        mpin: str,
        totp_secret: str,
        environment: str = "prod",
    ):
        self.consumer_key = consumer_key
        self.ucc = ucc
        self.mobile_number = mobile_number
        self.mpin = mpin
        self.totp_secret = (totp_secret or "").replace(" ", "").strip().upper()
        self.environment = environment
        self._api: Any | None = None
        self.jwt_token: str | None = None
        self.refresh_token: str | None = None
        self.feed_token: str | None = None
        self.base_url: str | None = None
        self.client_code = ucc

    def _ensure_api(self) -> Any:
        if self._api is None:
            NeoAPI = _import_neo_api()
            self._api = NeoAPI(
                environment=self.environment,
                access_token=None,
                neo_fin_key=None,
                consumer_key=self.consumer_key,
            )
        return self._api

    def _totp_code(self) -> str:
        if not self.totp_secret:
            raise KotakNeoAuthError("TOTP secret is not configured")
        try:
            return pyotp.TOTP(self.totp_secret).now()
        except Exception as exc:
            raise KotakNeoAuthError(f"Invalid TOTP secret: {exc}") from exc

    async def login(self) -> dict[str, Any]:
        """TOTP login + MPIN validation → trade session."""
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._login_sync)

    def _login_sync(self) -> dict[str, Any]:
        api = self._ensure_api()
        totp = self._totp_code()
        mobile = self.mobile_number.strip()
        if mobile and not mobile.startswith("+"):
            # Neo expects country code; default India when user pastes 10 digits.
            if mobile.isdigit() and len(mobile) == 10:
                mobile = f"+91{mobile}"
        try:
            api.totp_login(mobile_number=mobile, ucc=self.ucc, totp=totp)
            api.totp_validate(mpin=self.mpin)
        except KotakNeoAuthError:
            raise
        except Exception as exc:
            raise KotakNeoAuthError(str(exc) or "Kotak Neo login failed") from exc

        # SDK stores session on the instance; harvest common attribute names.
        token = (
            getattr(api, "trade_token", None)
            or getattr(api, "session_token", None)
            or getattr(api, "access_token", None)
            or ""
        )
        sid = getattr(api, "sid", None) or getattr(api, "trading_sid", None) or ""
        base = getattr(api, "base_url", None) or getattr(api, "baseUrl", None)
        self.jwt_token = str(token or sid or "kotak-session")
        self.refresh_token = str(sid or token or "")
        self.feed_token = None
        self.base_url = str(base) if base else None
        return {
            "client_code": self.ucc,
            "jwt_token": self.jwt_token,
            "refresh_token": self.refresh_token,
            "feed_token": None,
            "base_url": self.base_url,
            "expires_at": None,
        }

    async def verify_session(self) -> None:
        import asyncio

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._verify_session_sync)

    def _verify_session_sync(self) -> None:
        api = self._ensure_api()
        try:
            # limits() is a cheap authenticated call
            if hasattr(api, "limits"):
                api.limits(segment="ALL", exchange="ALL", product="ALL")
        except Exception as exc:
            raise KotakNeoAPIError(f"Session verification failed: {exc}") from exc

    def cache_blob(self) -> str:
        import json

        return json.dumps(
            {
                "jwt_token": self.jwt_token,
                "refresh_token": self.refresh_token,
                "feed_token": self.feed_token,
                "base_url": self.base_url,
                "client_code": self.ucc,
            }
        )

    @classmethod
    def from_cache_blob(
        cls,
        *,
        consumer_key: str,
        ucc: str,
        mobile_number: str,
        mpin: str,
        totp_secret: str,
        blob: str,
        environment: str = "prod",
    ) -> "KotakNeoClient":
        import json

        client = cls(
            consumer_key=consumer_key,
            ucc=ucc,
            mobile_number=mobile_number,
            mpin=mpin,
            totp_secret=totp_secret,
            environment=environment,
        )
        try:
            data = json.loads(blob)
        except (TypeError, json.JSONDecodeError):
            return client
        client.jwt_token = data.get("jwt_token")
        client.refresh_token = data.get("refresh_token")
        client.feed_token = data.get("feed_token")
        client.base_url = data.get("base_url")
        # Re-login is still required for SDK object; cache only proves prior success.
        return client

    async def place_order(self, request: PlaceOrderRequest) -> dict[str, Any]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._place_order_sync, request)

    def _place_order_sync(self, request: PlaceOrderRequest) -> dict[str, Any]:
        api = self._ensure_api()
        if not self.jwt_token:
            raise KotakNeoAuthError("Not logged in to Kotak Neo")
        try:
            # Ensure session exists on SDK instance
            if not getattr(api, "trade_token", None) and not getattr(api, "session_token", None):
                self._login_sync()
            response = api.place_order(
                exchange_segment=_exchange_segment(request.exchange),
                product=_product(request.producttype, request.exchange),
                price=str(request.price or "0"),
                order_type=_order_type(request.ordertype),
                quantity=str(request.quantity),
                validity=str(request.duration or "DAY"),
                trading_symbol=str(request.tradingsymbol),
                transaction_type=_side(request.transactiontype),
                amo="NO",
                disclosed_quantity="0",
                market_protection="0",
                pf="N",
                trigger_price=str(getattr(request, "triggerprice", None) or "0"),
                tag=None,
            )
        except KotakNeoAuthError:
            raise
        except Exception as exc:
            raise KotakNeoAPIError(str(exc) or "Kotak Neo place_order failed") from exc
        return self._normalize_order_response(response)

    def _normalize_order_response(self, response: Any) -> dict[str, Any]:
        if isinstance(response, dict):
            data = response.get("data") if isinstance(response.get("data"), dict) else response
            order_id = (
                (data or {}).get("orderId")
                or (data or {}).get("order_id")
                or (data or {}).get("nOrdNo")
                or (data or {}).get("NOrdNo")
                or response.get("orderId")
                or response.get("nOrdNo")
            )
            return {
                "status": True,
                "message": response.get("message") or response.get("stat") or "Order placed",
                "data": {"orderid": str(order_id) if order_id is not None else None, **(data or {})},
            }
        return {"status": True, "message": str(response), "data": {"orderid": None}}

    async def cancel_order(self, request: CancelOrderRequest) -> dict[str, Any]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._cancel_order_sync, request)

    def _cancel_order_sync(self, request: CancelOrderRequest) -> dict[str, Any]:
        api = self._ensure_api()
        try:
            response = api.cancel_order(order_id=str(request.orderid))
        except Exception as exc:
            raise KotakNeoAPIError(str(exc) or "Kotak Neo cancel failed") from exc
        return {"status": True, "data": response if isinstance(response, dict) else {"raw": response}}

    async def modify_order(self, request: ModifyOrderRequest) -> dict[str, Any]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._modify_order_sync, request)

    def _modify_order_sync(self, request: ModifyOrderRequest) -> dict[str, Any]:
        api = self._ensure_api()
        try:
            response = api.modify_order(
                order_id=str(request.orderid),
                price=str(request.price or "0"),
                quantity=str(request.quantity or "0"),
                disclosed_quantity="0",
                trigger_price=str(request.triggerprice or "0"),
                validity="DAY",
                order_type=_order_type(request.ordertype or "L"),
            )
        except Exception as exc:
            raise KotakNeoAPIError(str(exc) or "Kotak Neo modify failed") from exc
        return {"status": True, "data": response if isinstance(response, dict) else {"raw": response}}

    async def get_ltp(self, request: LTPRequest) -> dict[str, Any]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._get_ltp_sync, request)

    def _get_ltp_sync(self, request: LTPRequest) -> dict[str, Any]:
        api = self._ensure_api()
        token = str(request.symboltoken)
        segment = _exchange_segment(request.exchange)
        try:
            quotes = api.quotes(
                instrument_tokens=[{"instrument_token": token, "exchange_segment": segment}],
                quote_type="ltp",
            )
        except Exception as exc:
            raise KotakNeoAPIError(str(exc) or "Kotak Neo quotes failed") from exc
        ltp = None
        if isinstance(quotes, dict):
            data = quotes.get("data") or quotes.get("result") or quotes
            if isinstance(data, list) and data:
                row = data[0]
                ltp = row.get("ltp") or row.get("last_price") or row.get("LTP")
            elif isinstance(data, dict):
                ltp = data.get("ltp") or data.get("last_price")
        return {"status": True, "data": {request.tradingsymbol: {"ltp": ltp}}}

    async def search_scrip(self, exchange: str, searchscrip: str) -> dict[str, Any]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._search_scrip_sync, exchange, searchscrip)

    def _search_scrip_sync(self, exchange: str, searchscrip: str) -> dict[str, Any]:
        api = self._ensure_api()
        segment = _exchange_segment(exchange)
        try:
            rows = api.search_scrip(exchange_segment=segment, symbol=str(searchscrip).upper())
        except Exception as exc:
            raise KotakNeoAPIError(str(exc) or "Kotak Neo search failed") from exc
        return {"status": True, "data": rows if isinstance(rows, list) else [rows]}

    async def get_scrip_master_paths(self) -> dict[str, Any]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._scrip_master_sync)

    def _scrip_master_sync(self) -> dict[str, Any]:
        api = self._ensure_api()
        if not self.jwt_token:
            raise KotakNeoAuthError("Not logged in to Kotak Neo")
        try:
            if not getattr(api, "configuration", None) or not getattr(
                getattr(api, "configuration", None), "edit_token", None
            ):
                self._login_sync()
            raw = api.scrip_master()
        except Exception as exc:
            raise KotakNeoAPIError(str(exc) or "Kotak Neo scrip_master failed") from exc
        return raw if isinstance(raw, dict) else {"raw": raw}

    def neo_api(self) -> Any:
        """Return the underlying NeoAPI instance (must be logged in)."""
        return self._ensure_api()

    async def get_candles(
        self,
        request: CandleRequest,
        *,
        retries: int = 2,
        timeout: float | None = None,
        tradingsymbol: str | None = None,
    ) -> dict[str, Any]:
        """Return Angel-shaped candle payload.

        Tries Neo historical endpoint when available, then Yahoo Finance for
        cash equities / indices. Soft-fails to empty data (callers may bridge
        to Angel or DB cache). F&O without history returns empty data.
        """
        import asyncio

        from trading_shared.broker.historical import (
            angel_shaped_candles,
            fetch_neo_historical_candles,
            fetch_yahoo_candles,
            yahoo_ticker,
        )

        wait = float(timeout) if timeout is not None else 30.0

        # Ensure session so base_url / tokens exist
        if not self.jwt_token:
            await self.login()

        symbol = str(tradingsymbol or "").strip()
        auth = self.jwt_token or self.refresh_token or self.consumer_key or ""
        base = self.base_url or ""
        y_symbol = symbol or str(request.symboltoken or "")
        can_yahoo = bool(yahoo_ticker(y_symbol, request.exchange))

        last_exc: Exception | None = None
        for attempt in range(max(1, int(retries) + 1)):
            rows: list = []
            try:
                if base and auth:
                    try:
                        rows = await fetch_neo_historical_candles(
                            base_url=base,
                            auth_token=str(auth),
                            exchange=request.exchange,
                            symboltoken=request.symboltoken,
                            interval=request.interval,
                            fromdate=request.fromdate,
                            todate=request.todate,
                            timeout=wait,
                        )
                    except Exception as neo_exc:
                        logger.debug("Neo historical unavailable: %s", neo_exc)
                        rows = []
                if not rows and can_yahoo:
                    rows = await fetch_yahoo_candles(
                        symbol=y_symbol,
                        exchange=request.exchange,
                        interval=request.interval,
                        fromdate=request.fromdate,
                        todate=request.todate,
                        timeout=wait,
                    )
                return angel_shaped_candles(rows)
            except Exception as exc:
                last_exc = exc
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if attempt < retries:
                    await asyncio.sleep(0.4 * (attempt + 1))
                    continue
                logger.warning("Kotak get_candles failed: %s", exc)
                # Prefer empty payload over a hard fail so desk backtests can
                # fall back to Angel history / DB cache with a clear message.
                if status is not None:
                    raise KotakNeoAPIError(
                        str(exc) or "Kotak candle fetch failed",
                        status_code=int(status),
                    ) from exc
                break
        if last_exc:
            logger.warning("Kotak get_candles returning empty after error: %s", last_exc)
        return angel_shaped_candles([])

    async def get_profile(self) -> dict[str, Any]:
        return {"status": True, "data": {"clientcode": self.ucc, "broker": "kotak_neo"}}


    async def get_rms_limits(
        self,
        *,
        retries: int | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        import asyncio

        _ = retries, timeout  # hot-path parity with Angel client
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._limits_sync)

    def _limits_sync(self) -> dict[str, Any]:
        api = self._ensure_api()
        try:
            raw = api.limits(segment="ALL", exchange="ALL", product="ALL")
        except Exception as exc:
            raise KotakNeoAPIError(str(exc) or "Kotak Neo limits failed") from exc
        data = raw if isinstance(raw, dict) else {"raw": raw}
        # Flatten common Kotak nesting so parse_rms_funds can find cash fields
        if isinstance(data.get("data"), dict):
            nested = data["data"]
            merged = {**nested, **{k: v for k, v in data.items() if k != "data"}}
            data = merged
        return {"status": True, "data": data}

    async def get_holdings(self) -> dict[str, Any]:
        import asyncio

        loop = asyncio.get_running_loop()

        def _run():
            api = self._ensure_api()
            return api.holdings()

        try:
            raw = await loop.run_in_executor(None, _run)
        except Exception as exc:
            raise KotakNeoAPIError(str(exc)) from exc
        rows = raw.get("data") if isinstance(raw, dict) else raw
        if not isinstance(rows, list):
            rows = rows.get("holdings") if isinstance(rows, dict) else []
            if not isinstance(rows, list):
                rows = [raw] if isinstance(raw, dict) else []
        return {"status": True, "data": rows}

    async def get_positions(
        self,
        *,
        retries: int | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        import asyncio

        _ = retries, timeout
        loop = asyncio.get_running_loop()

        def _run():
            api = self._ensure_api()
            return api.positions()

        try:
            raw = await loop.run_in_executor(None, _run)
        except Exception as exc:
            raise KotakNeoAPIError(str(exc)) from exc
        rows = raw.get("data") if isinstance(raw, dict) else raw
        if isinstance(rows, dict):
            rows = rows.get("positions") or rows.get("netPositions") or []
        if not isinstance(rows, list):
            rows = []
        normalized = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = (
                row.get("tradingsymbol")
                or row.get("trdSymbol")
                or row.get("tradingSymbol")
                or row.get("symbol")
                or ""
            )
            qty = row.get("netqty") or row.get("netQty") or row.get("quantity") or row.get("qty") or 0
            normalized.append(
                {
                    **row,
                    "tradingsymbol": symbol,
                    "netqty": qty,
                    "averageprice": row.get("averageprice") or row.get("avgPrice") or row.get("avg_price") or 0,
                    "ltp": row.get("ltp") or row.get("LTP") or 0,
                    "pnl": row.get("pnl") or row.get("unrealised") or row.get("unrealized") or 0,
                    "producttype": row.get("producttype") or row.get("product") or row.get("prod"),
                }
            )
        return {"status": True, "data": normalized}

    async def logout(self) -> None:
        api = self._ensure_api()
        try:
            if hasattr(api, "logout"):
                api.logout()
        except Exception:
            logger.debug("Kotak Neo logout ignored", exc_info=True)
        self.jwt_token = None
