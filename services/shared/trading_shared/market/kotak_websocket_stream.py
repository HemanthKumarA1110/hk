"""Kotak Neo HSM WebSocket streaming wrapper.

Normalizes feed messages into Angel SmartWebSocketV2-shaped dicts so
``parse_tick`` / StreamManager can stay broker-agnostic.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from trading_shared.broker.kotak_neo.scrip_master import resolve_tick_token
from trading_shared.market.constants import NSE_CM, NSE_FO, PRICE_DIVISOR

logger = logging.getLogger(__name__)

_SEGMENT_EXCHANGE_TYPE = {
    "nse_cm": NSE_CM,
    "NSE": NSE_CM,
    "nse_fo": NSE_FO,
    "NFO": NSE_FO,
    "bse_cm": 3,
    "bse_fo": 4,
}


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_paise(rupees: float) -> int:
    return int(round(float(rupees) * PRICE_DIVISOR))


def kotak_feed_to_angel_raw(item: dict[str, Any]) -> dict[str, Any] | None:
    """Convert one Kotak HSM tick dict into Angel ``on_data`` payload shape."""
    if not isinstance(item, dict):
        return None
    raw_tk = item.get("tk") or item.get("instrument_token")
    if raw_tk is None or str(raw_tk).strip() == "":
        return None

    segment = str(item.get("e") or item.get("exchange_segment") or "nse_cm").strip()
    exchange_type = _SEGMENT_EXCHANGE_TYPE.get(segment, NSE_CM)

    # Index feed uses ``iv`` / openingPrice; stock feed uses ``ltp`` / ``op``
    is_index = str(item.get("name") or "").lower() == "if" or ("iv" in item and "ltp" not in item)
    if is_index:
        ltp = _as_float(item.get("iv") or item.get("last_traded_price"))
        open_px = _as_float(item.get("openingPrice") or item.get("op") or item.get("open"))
        high_px = _as_float(item.get("highPrice") or item.get("h") or item.get("high"))
        low_px = _as_float(item.get("lowPrice") or item.get("lo") or item.get("low"))
        close_px = _as_float(item.get("ic") or item.get("c") or item.get("close") or ltp)
        volume = 0.0
        oi = 0.0
        avg = ltp
    else:
        ltp = _as_float(item.get("ltp") or item.get("last_traded_price"))
        open_px = _as_float(item.get("op") or item.get("open"))
        high_px = _as_float(item.get("h") or item.get("high"))
        low_px = _as_float(item.get("lo") or item.get("low"))
        close_px = _as_float(item.get("c") or item.get("close") or ltp)
        volume = _as_float(item.get("v") or item.get("volume"))
        oi = _as_float(item.get("oi") or item.get("open_interest"))
        avg = _as_float(item.get("ap") or item.get("average_price") or ltp)

    if ltp <= 0 and open_px <= 0:
        return None

    return {
        "token": resolve_tick_token(str(raw_tk)),
        "exchange_type": exchange_type,
        "last_traded_price": _to_paise(ltp),
        "open_price_of_the_day": _to_paise(open_px),
        "high_price_of_the_day": _to_paise(high_px),
        "low_price_of_the_day": _to_paise(low_px),
        "closed_price": _to_paise(close_px),
        "volume_trade_for_the_day": volume,
        "open_interest": oi,
        "open_interest_change_percentage": 0,
        "average_traded_price": _to_paise(avg),
        "exchange_timestamp": item.get("ltt") or item.get("tvalue") or item.get("last_traded_time"),
        "subscription_mode_val": "kotak_neo",
    }


class KotakNeoWebSocketStream:
    """Thread-based NeoAPI.subscribe client with Angel-shaped tick callbacks."""

    def __init__(
        self,
        neo_api: Any,
        on_tick: Callable[[dict[str, Any]], None],
    ):
        self._api = neo_api
        self.on_tick = on_tick
        self._connected = False
        self._stock_tokens: list[dict[str, str]] = []
        self._index_tokens: list[dict[str, str]] = []
        self._lock = threading.Lock()
        self._started = False

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def _subscriptions(self) -> list[dict[str, Any]]:
        # Shape compatible with StreamManager status counting
        groups: list[dict[str, Any]] = []
        if self._index_tokens:
            groups.append({"tokens": [t["instrument_token"] for t in self._index_tokens]})
        if self._stock_tokens:
            groups.append({"tokens": [t["instrument_token"] for t in self._stock_tokens]})
        return groups

    def set_subscriptions(
        self,
        *,
        index_tokens: list[dict[str, str]] | None = None,
        stock_tokens: list[dict[str, str]] | None = None,
    ) -> None:
        self._index_tokens = list(index_tokens or [])
        self._stock_tokens = list(stock_tokens or [])

    def _wire_callbacks(self) -> None:
        self._api.on_message = self._on_message
        self._api.on_error = self._on_error
        self._api.on_open = self._on_open
        self._api.on_close = self._on_close

    def _on_open(self, *_args: Any) -> None:
        self._connected = True
        logger.info("Kotak Neo WebSocket connected")

    def _on_close(self, *_args: Any) -> None:
        self._connected = False
        logger.warning("Kotak Neo WebSocket closed")

    def _on_error(self, error: Any) -> None:
        self._connected = False
        logger.error("Kotak Neo WebSocket error: %s", error)

    def _emit_raw_items(self, items: Any) -> None:
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            raw = kotak_feed_to_angel_raw(item)
            if not raw:
                continue
            try:
                self.on_tick(raw)
            except Exception:
                logger.exception("Kotak tick callback failed")

    def _on_message(self, message: Any) -> None:
        if isinstance(message, str):
            return
        if isinstance(message, dict):
            msg_type = message.get("type")
            if msg_type in ("stock_feed", "quotes"):
                self._emit_raw_items(message.get("data"))
                return
            if message.get("tk") or message.get("instrument_token"):
                self._emit_raw_items(message)
                return
            return
        if isinstance(message, list):
            self._emit_raw_items(message)

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._wire_callbacks()
            # Indices first (isIndex=True), then cash/FO scrips
            if self._index_tokens:
                self._api.subscribe(instrument_tokens=self._index_tokens, isIndex=True, isDepth=False)
            if self._stock_tokens:
                # Neo allows large batches; chunk to keep payloads modest
                chunk_size = 200
                for i in range(0, len(self._stock_tokens), chunk_size):
                    chunk = self._stock_tokens[i : i + chunk_size]
                    self._api.subscribe(instrument_tokens=chunk, isIndex=False, isDepth=False)
            self._started = True
            # Connection becomes true on on_open; mark tentatively if socket already up
            neo_ws = getattr(self._api, "NeoWebSocket", None)
            if neo_ws is not None and getattr(neo_ws, "is_hsw_open", 0) == 1:
                self._connected = True

    def stop(self) -> None:
        with self._lock:
            try:
                tokens = self._index_tokens + self._stock_tokens
                if tokens and hasattr(self._api, "un_subscribe"):
                    if self._index_tokens:
                        self._api.un_subscribe(
                            instrument_tokens=self._index_tokens, isIndex=True, isDepth=False
                        )
                    if self._stock_tokens:
                        self._api.un_subscribe(
                            instrument_tokens=self._stock_tokens, isIndex=False, isDepth=False
                        )
            except Exception:
                logger.debug("Kotak unsubscribe ignored", exc_info=True)
            try:
                neo_ws = getattr(self._api, "NeoWebSocket", None)
                if neo_ws is not None and getattr(neo_ws, "hsWebsocket", None):
                    neo_ws.hsWebsocket.close()
            except Exception:
                logger.debug("Kotak websocket close ignored", exc_info=True)
            self._connected = False
            self._started = False

    @staticmethod
    def build_subscriptions(
        *,
        index_tokens: list[str],
        nse_cm_tokens: list[str],
        nse_fo_tokens: list[str],
        index_subscribe_names: dict[str, str] | None = None,
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """Build Neo ``instrument_tokens`` lists for index + stock feeds."""
        names = index_subscribe_names or {}
        index_payload: list[dict[str, str]] = []
        for token in index_tokens:
            instrument = names.get(str(token), str(token))
            index_payload.append({"instrument_token": instrument, "exchange_segment": "nse_cm"})

        stock_payload: list[dict[str, str]] = []
        seen: set[str] = set()
        for token in nse_cm_tokens:
            key = f"nse_cm|{token}"
            if key in seen:
                continue
            seen.add(key)
            stock_payload.append({"instrument_token": str(token), "exchange_segment": "nse_cm"})
        for token in nse_fo_tokens:
            key = f"nse_fo|{token}"
            if key in seen:
                continue
            seen.add(key)
            stock_payload.append({"instrument_token": str(token), "exchange_segment": "nse_fo"})
        return index_payload, stock_payload
