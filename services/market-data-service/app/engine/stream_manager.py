"""Central live stream orchestrator (Angel One SmartAPI + Kotak Neo HSM)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

import redis
from sqlalchemy.orm import Session

from trading_shared.broker.catalog import ANGEL_ONE, KOTAK_NEO, normalize_broker_id
from trading_shared.config import get_settings
from trading_shared.db.session import SessionLocal
from trading_shared.market.analytics import black_scholes_greeks, compute_pcr, parse_tick
from trading_shared.market.scrip_master import (
    REDIS_SCRIP_UPDATED_KEY,
    REDIS_STREAM_BROKER_KEY,
    REDIS_STREAM_RESTART_KEY,
    ScripMasterService,
    index_strike_step,
    parse_option_strike_symbol,
)
from trading_shared.market.websocket_stream import AngelOneWebSocketStream
from trading_shared.models import MarketCandle, OptionChainSnapshot

from trading_shared.market.constants import REDIS_STREAM_DESIRED_KEY
from trading_shared.market.redis_bus import MarketRedisBus
from trading_shared.market.scanner import MarketScanner
from app.engine.candle_builder import CandleBuilder

logger = logging.getLogger(__name__)

STREAM_DESIRED_ON = "on"
STREAM_DESIRED_OFF = "off"


class StreamStartError(Exception):
    """Raised when live market stream cannot be started."""


class StreamManager:
    _instance: "StreamManager | None" = None

    def __init__(self):
        settings = get_settings()
        self.settings = settings
        self.redis_bus = MarketRedisBus(settings.REDIS_URL)
        self.redis_raw = redis.from_url(settings.REDIS_URL, decode_responses=True)
        self.scrip_service = ScripMasterService(self.redis_raw)
        self.candle_builder = CandleBuilder()
        self.scanner = MarketScanner(self.redis_bus, self.scrip_service)
        self.stream: Any | None = None
        self.stream_broker: str = ANGEL_ONE
        self.ticks_received = 0
        self.last_tick_at: datetime | None = None
        self.scanner_task: asyncio.Task | None = None
        self._token_symbol_map: dict[str, str] = {}
        self._running = False
        self._kotak_client: Any | None = None
        # Spot used when FO options were last subscribed (re-seed/restart when drift is large).
        self._fo_spot_anchor: dict[str, float] = {}

    @classmethod
    def get(cls) -> "StreamManager":
        if cls._instance is None:
            cls._instance = StreamManager()
        return cls._instance

    def resolve_stream_broker(self) -> str:
        preferred = self.redis_raw.get(REDIS_STREAM_BROKER_KEY)
        if preferred:
            return normalize_broker_id(preferred)
        if self.redis_raw.get("kotak_neo:system:session"):
            return KOTAK_NEO
        return ANGEL_ONE

    def consume_restart_flag(self) -> bool:
        raw = self.redis_raw.get(REDIS_STREAM_RESTART_KEY)
        if raw in ("1", "true", "yes"):
            self.redis_raw.delete(REDIS_STREAM_RESTART_KEY)
            return True
        return False

    def needs_broker_restart(self) -> bool:
        preferred = self.resolve_stream_broker()
        return bool(self._running and self.stream_broker and preferred != self.stream_broker)

    async def start(self) -> dict[str, Any]:
        self.set_desired(True)
        preferred = self.resolve_stream_broker()
        force_restart = self.consume_restart_flag() or self.needs_broker_restart()
        if force_restart and self._running:
            logger.info(
                "Restarting market stream (broker=%s previous=%s)",
                preferred,
                self.stream_broker,
            )
            await self._stop_stream_keep_desired()

        if self._running and self.stream and self.stream.connected:
            return self._status_with_message("Live stream already connected")

        if self._running:
            await self._stop_stream_keep_desired()

        broker = preferred
        self.stream_broker = broker
        self.redis_raw.set(REDIS_STREAM_BROKER_KEY, broker)

        if broker == KOTAK_NEO:
            return await self._start_kotak()
        return await self._start_angel()

    async def _ensure_scrip_for_broker(self, broker: str) -> None:
        try:
            if broker == KOTAK_NEO:
                if not self.scrip_service.ensure_loaded() or self.scrip_service.source() != KOTAK_NEO:
                    await self.scrip_service.refresh_kotak(force=True)
            else:
                if not self.scrip_service.ensure_loaded() or self.scrip_service.source() == KOTAK_NEO:
                    await self.scrip_service.refresh(force=True)
        except Exception as exc:
            logger.warning("Scrip master refresh failed during stream start: %s", exc)
            if not self.scrip_service.ensure_loaded():
                raise StreamStartError(
                    "Scrip master unavailable. Retry after broker connect or check network."
                ) from exc

    async def _start_angel(self) -> dict[str, Any]:
        await self._ensure_scrip_for_broker(ANGEL_ONE)

        session = self._load_angel_system_session()
        if not session:
            raise StreamStartError("No Angel One session found. Connect broker from Live Trading first.")
        if not session.get("jwt_token"):
            raise StreamStartError("Broker JWT missing. Reconnect Angel One and try again.")
        if not session.get("feed_token"):
            raise StreamStartError(
                "Feed token missing. Disconnect and reconnect Angel One to enable live streaming."
            )

        api_key = session.get("api_key") or self.settings.ANGEL_API_KEY
        if not api_key:
            raise StreamStartError(
                "API key missing for websocket. Save broker credentials or set ANGEL_API_KEY."
            )

        nse_cm_tokens, nse_fo_tokens, self._token_symbol_map = self._build_subscription_universe()
        if not nse_cm_tokens and not nse_fo_tokens:
            raise StreamStartError("No subscription tokens available from scrip master.")

        token_groups = AngelOneWebSocketStream.build_token_groups(nse_cm_tokens, nse_fo_tokens)
        self.stream = AngelOneWebSocketStream(
            auth_token=session["jwt_token"],
            api_key=api_key,
            client_code=session["client_code"],
            feed_token=session["feed_token"],
            on_tick=self._handle_tick,
        )
        self.stream.set_subscriptions(token_groups)
        try:
            self.stream.start()
        except Exception as exc:
            self.stream = None
            raise StreamStartError(
                f"WebSocket failed to start: {exc}. Reconnect Angel One and try again."
            ) from exc
        self._running = True
        self.scanner_task = asyncio.create_task(self._scanner_loop())

        for _ in range(10):
            await asyncio.sleep(0.5)
            if self.stream.connected:
                break

        self._seed_option_chains()
        status = self._status_with_message(
            "Live stream connected"
            if self.stream.connected
            else "Stream started but websocket not connected yet — check feed token and retry"
        )
        self.redis_bus.store_stream_status(status)
        logger.info(
            "Market stream started broker=angel_one connected=%s cm=%s fo=%s",
            self.stream.connected,
            len(nse_cm_tokens),
            len(nse_fo_tokens),
        )
        return status

    async def _start_kotak(self) -> dict[str, Any]:
        from trading_shared.broker.kotak_neo.scrip_master import (
            KOTAK_INDEX_META,
            resolve_index_subscribe_token,
            urls_from_scrip_master_response,
        )
        from trading_shared.broker.kotak_neo.session_manager import KotakNeoSessionManager
        from trading_shared.market.kotak_websocket_stream import KotakNeoWebSocketStream

        session = self._load_kotak_system_session()
        if not session:
            raise StreamStartError(
                "No Kotak Neo session found. Connect Kotak from Account / Live Trading first."
            )

        user_id = session.get("user_id")
        if not user_id:
            raise StreamStartError("Kotak system session missing user_id. Reconnect Kotak Neo.")

        db = SessionLocal()
        file_urls = None
        try:
            manager = KotakNeoSessionManager(db, self.redis_raw)
            client = await manager.get_client_for_user(int(user_id))
            self._kotak_client = client
            try:
                paths = await client.get_scrip_master_paths()
                file_urls = urls_from_scrip_master_response(paths)
            except Exception as exc:
                logger.warning("Kotak scrip_master API failed; using public CSV URLs: %s", exc)
                file_urls = None
        except Exception as exc:
            raise StreamStartError(f"Kotak Neo login failed for streaming: {exc}") from exc
        finally:
            db.close()

        try:
            if file_urls:
                await self.scrip_service.refresh_kotak(file_paths=file_urls, force=True)
            else:
                await self._ensure_scrip_for_broker(KOTAK_NEO)
        except Exception as exc:
            raise StreamStartError(f"Kotak scrip master unavailable: {exc}") from exc

        nse_cm_tokens, nse_fo_tokens, self._token_symbol_map = self._build_subscription_universe()
        if not nse_cm_tokens and not nse_fo_tokens:
            raise StreamStartError("No subscription tokens available from Kotak scrip master.")

        index_tokens: list[str] = []
        stock_cm: list[str] = []
        index_token_set = {meta["token"] for meta in KOTAK_INDEX_META.values()}
        for token in nse_cm_tokens:
            if str(token) in index_token_set:
                index_tokens.append(str(token))
            else:
                stock_cm.append(str(token))

        index_names = {tok: resolve_index_subscribe_token(tok) for tok in index_tokens}
        index_payload, stock_payload = KotakNeoWebSocketStream.build_subscriptions(
            index_tokens=index_tokens,
            nse_cm_tokens=stock_cm,
            nse_fo_tokens=nse_fo_tokens,
            index_subscribe_names=index_names,
        )

        self.stream = KotakNeoWebSocketStream(client.neo_api(), on_tick=self._handle_tick)
        self.stream.set_subscriptions(index_tokens=index_payload, stock_tokens=stock_payload)
        try:
            self.stream.start()
        except Exception as exc:
            self.stream = None
            self._kotak_client = None
            raise StreamStartError(
                f"Kotak WebSocket failed to start: {exc}. Reconnect Kotak Neo and try again."
            ) from exc

        self._running = True
        self.scanner_task = asyncio.create_task(self._scanner_loop())

        for _ in range(10):
            await asyncio.sleep(0.5)
            if self.stream.connected:
                break

        self._seed_option_chains()
        status = self._status_with_message(
            "Live stream connected (Kotak Neo)"
            if self.stream.connected
            else "Stream started but Kotak websocket not connected yet — reconnect and retry"
        )
        self.redis_bus.store_stream_status(status)
        logger.info(
            "Market stream started broker=kotak_neo connected=%s idx=%s cm=%s fo=%s",
            self.stream.connected,
            len(index_payload),
            len(stock_cm),
            len(nse_fo_tokens),
        )
        return status

    async def _stop_stream_keep_desired(self) -> None:
        """Tear down websocket/scanner without flipping desired=off (used for reconnect)."""
        self._running = False
        if self.scanner_task:
            self.scanner_task.cancel()
            self.scanner_task = None
        if self.stream:
            self.stream.stop()
            self.stream = None
        self._kotak_client = None
        self._fo_spot_anchor = {}

    async def stop(self) -> dict[str, Any]:
        self.set_desired(False)
        await self._stop_stream_keep_desired()
        status = self._status_with_message("Live market stream stopped")
        self.redis_bus.store_stream_status(status)
        return status

    def is_desired(self) -> bool:
        return self.redis_raw.get(REDIS_STREAM_DESIRED_KEY) == STREAM_DESIRED_ON

    def set_desired(self, enabled: bool) -> None:
        self.redis_raw.set(REDIS_STREAM_DESIRED_KEY, STREAM_DESIRED_ON if enabled else STREAM_DESIRED_OFF)

    def status(self) -> dict[str, Any]:
        return self._status_with_message(None)

    def _status_with_message(self, message: str | None) -> dict[str, Any]:
        subscriptions = 0
        if self.stream and getattr(self.stream, "_subscriptions", None):
            for group in self.stream._subscriptions:
                subscriptions += len(group.get("tokens", []))
        desired = self.is_desired()
        socket_connected = bool(self.stream and self.stream.connected)
        # Prefer live evidence: recent ticks mean the feed is up even if SmartAPI
        # briefly cleared its connected flag after a non-fatal on_error.
        tick_fresh = False
        if self.last_tick_at:
            age = (datetime.now(timezone.utc) - self.last_tick_at).total_seconds()
            tick_fresh = age <= 15
        connected = socket_connected or (self._running and tick_fresh)
        payload = {
            "connected": connected,
            "socket_connected": socket_connected,
            "desired": desired,
            "enabled": desired,
            "broker": self.stream_broker or self.resolve_stream_broker(),
            "subscriptions": subscriptions,
            "ticks_received": self.ticks_received,
            "last_tick_at": self.last_tick_at.isoformat() if self.last_tick_at else None,
            "scanner_running": self._running,
            "scrip_master_updated_at": self.redis_raw.get(REDIS_SCRIP_UPDATED_KEY),
            "scrip_master_source": (
                self.scrip_service.source() if self.scrip_service.ensure_loaded() else None
            ),
        }
        if message:
            payload["message"] = message
        return payload

    def _resolve_user_id(self, client_code: str | None) -> int | None:
        if not client_code:
            return None
        db = SessionLocal()
        try:
            from trading_shared.models import BrokerSession

            session = (
                db.query(BrokerSession)
                .filter(
                    BrokerSession.client_code == client_code,
                    BrokerSession.is_active.is_(True),
                )
                .order_by(BrokerSession.created_at.desc())
                .first()
            )
            return session.user_id if session else None
        finally:
            db.close()

    def _resolve_api_key(self, user_id: int | None) -> str:
        if self.settings.ANGEL_API_KEY:
            return self.settings.ANGEL_API_KEY
        if not user_id:
            return ""
        db = SessionLocal()
        try:
            from trading_shared.models import BrokerCredential
            from trading_shared.security.encryption import decrypt_value

            cred = (
                db.query(BrokerCredential)
                .filter(BrokerCredential.user_id == user_id, BrokerCredential.is_active.is_(True))
                .first()
            )
            if cred:
                return decrypt_value(cred.encrypted_api_key, self.settings.ENCRYPTION_KEY)
        except Exception:
            logger.exception("Failed to resolve API key for user_id=%s", user_id)
        finally:
            db.close()
        return ""

    def _load_angel_system_session(self) -> dict[str, Any] | None:
        blob = self.redis_raw.get("angel_one:system:session")
        if blob:
            payload = json.loads(blob)
            had_api_key = bool(payload.get("api_key") or self.settings.ANGEL_API_KEY)
            api_key = payload.get("api_key") or self.settings.ANGEL_API_KEY
            if not api_key:
                user_id = payload.get("user_id") or self._resolve_user_id(payload.get("client_code"))
                api_key = self._resolve_api_key(user_id)
            payload["api_key"] = api_key
            if api_key and not had_api_key:
                self.redis_raw.setex("angel_one:system:session", 3600 * 8, json.dumps(payload))
            return payload

        db = SessionLocal()
        try:
            from trading_shared.models import BrokerSession

            session = (
                db.query(BrokerSession)
                .filter(
                    BrokerSession.is_active.is_(True),
                    BrokerSession.broker_name == ANGEL_ONE,
                )
                .order_by(BrokerSession.created_at.desc())
                .first()
            )
            if not session:
                return None
            return {
                "jwt_token": session.jwt_token,
                "refresh_token": session.refresh_token,
                "feed_token": session.feed_token,
                "client_code": session.client_code,
                "api_key": self._resolve_api_key(session.user_id),
                "user_id": session.user_id,
            }
        finally:
            db.close()

    def _load_kotak_system_session(self) -> dict[str, Any] | None:
        blob = self.redis_raw.get("kotak_neo:system:session")
        if blob:
            return json.loads(blob)

        db = SessionLocal()
        try:
            from trading_shared.models import BrokerSession

            session = (
                db.query(BrokerSession)
                .filter(
                    BrokerSession.is_active.is_(True),
                    BrokerSession.broker_name == KOTAK_NEO,
                )
                .order_by(BrokerSession.created_at.desc())
                .first()
            )
            if not session:
                return None
            return {
                "jwt_token": session.jwt_token,
                "refresh_token": session.refresh_token,
                "feed_token": session.feed_token,
                "client_code": session.client_code,
                "user_id": session.user_id,
                "broker": KOTAK_NEO,
            }
        finally:
            db.close()

    def _load_system_session(self) -> dict[str, Any] | None:
        if self.resolve_stream_broker() == KOTAK_NEO:
            return self._load_kotak_system_session()
        return self._load_angel_system_session()

    def _spot_for_underlying(self, underlying: str, default: float) -> float:
        index_inst = self.scrip_service.index_token(underlying)
        if index_inst:
            tick = self.redis_bus.get_tick(1, index_inst.token)
            if tick and tick.get("ltp"):
                return float(tick["ltp"])
        chain = self.redis_bus.get_option_chain(underlying) or {}
        spot = chain.get("spot")
        if spot:
            try:
                return float(spot)
            except (TypeError, ValueError):
                pass
        return default

    def _build_subscription_universe(self) -> tuple[list[str], list[str], dict[str, str]]:
        token_symbol: dict[str, str] = {}
        nse_cm: list[str] = []
        nse_fo: list[str] = []

        for index in ("NIFTY", "BANKNIFTY"):
            inst = self.scrip_service.index_token(index)
            if inst:
                nse_cm.append(inst.token)
                token_symbol[inst.token] = index

        for inst in self.scrip_service.nifty50_equities():
            nse_cm.append(inst.token)
            token_symbol[inst.token] = inst.symbol

        nifty_spot = self._spot_for_underlying("NIFTY", 24000.0)
        bank_spot = self._spot_for_underlying("BANKNIFTY", 52000.0)
        # ATM-first per index so the FO token cap cannot starve Bank Nifty.
        # Window 12 strikes each side; keep closest contracts when capping.
        strike_window = 12
        per_index_option_budget = 48  # ~24 strikes × CE/PE, ATM-prioritized
        spots = (("NIFTY", nifty_spot), ("BANKNIFTY", bank_spot))

        for underlying, spot in spots:
            self._fo_spot_anchor[underlying] = float(spot)
            options = list(
                self.scrip_service.nearest_expiry_options(
                    underlying, spot, strike_window=strike_window
                )
            )
            options.sort(key=lambda inst: abs(float(inst.strike or 0) - float(spot)))
            for inst in options[:per_index_option_budget]:
                nse_fo.append(inst.token)
                token_symbol[inst.token] = inst.symbol
            for inst in self.scrip_service.futures_chain(underlying, count=2):
                nse_fo.append(inst.token)
                token_symbol[inst.token] = inst.symbol

        nse_cm = list(dict.fromkeys(nse_cm))[:40]
        # Was 80 and Nifty-first → BankNifty ATM often never subscribed (UI "waiting for FO quote").
        nse_fo = list(dict.fromkeys(nse_fo))[:120]
        return nse_cm, nse_fo, token_symbol

    def _seed_option_chains(self) -> None:
        """Publish ATM option rows from scrip master so UI has strikes before FO ticks land."""
        for underlying, default_spot in (("NIFTY", 24000.0), ("BANKNIFTY", 52000.0)):
            try:
                self._seed_option_chain(underlying, self._spot_for_underlying(underlying, default_spot))
            except Exception:
                logger.exception("Failed to seed option chain for %s", underlying)

    def _seed_option_chain(self, underlying: str, spot: float) -> None:
        if spot <= 0:
            return
        instruments = self.scrip_service.nearest_expiry_options(
            underlying, spot, strike_window=10
        )
        existing = self.redis_bus.get_option_chain(underlying) or {}
        existing_rows = existing.get("rows") or {}
        if isinstance(existing_rows, list):
            rows: dict[str, Any] = {
                row["symbol"]: row
                for row in existing_rows
                if isinstance(row, dict) and row.get("symbol")
            }
        elif isinstance(existing_rows, dict):
            rows = dict(existing_rows)
        else:
            rows = {}

        expiry = existing.get("expiry") or ""
        for inst in instruments:
            prior = rows.get(inst.symbol) or {}
            ltp = float(prior.get("ltp") or 0)
            oi = int(prior.get("oi") or 0)
            volume = int(prior.get("volume") or 0)
            tick = self.redis_bus.get_tick(2, inst.token)
            if tick:
                ltp = float(tick.get("ltp") or ltp)
                oi = int(tick.get("oi") or oi)
                volume = int(tick.get("volume") or volume)
            rows[inst.symbol] = {
                "symbol": inst.symbol,
                "token": inst.token,
                "strike": float(inst.strike or 0),
                "ltp": ltp,
                "oi": oi,
                "volume": volume,
                "option_type": "CE" if inst.symbol.endswith("CE") else "PE",
            }
            if inst.expiry and not expiry:
                expiry = inst.expiry

        total_ce_oi = sum(int(row.get("oi") or 0) for key, row in rows.items() if str(key).endswith("CE"))
        total_pe_oi = sum(int(row.get("oi") or 0) for key, row in rows.items() if str(key).endswith("PE"))
        payload = {
            "underlying": underlying,
            "expiry": expiry,
            "spot": spot,
            "rows": rows,
            "total_ce_oi": total_ce_oi,
            "total_pe_oi": total_pe_oi,
            "pcr": compute_pcr(total_ce_oi, total_pe_oi),
        }
        self.redis_bus.store_option_chain(underlying, payload)
        self._fo_spot_anchor[underlying] = float(spot)

    def _maybe_request_fo_resubscribe(self) -> None:
        """If live spot drifted far from FO subscription window, restart to re-subscribe ATM options."""
        for underlying, default_spot in (("NIFTY", 24000.0), ("BANKNIFTY", 52000.0)):
            spot = self._spot_for_underlying(underlying, 0.0)
            if spot <= 0:
                continue
            anchor = self._fo_spot_anchor.get(underlying)
            if not anchor:
                self._fo_spot_anchor[underlying] = spot
                continue
            max_drift = index_strike_step(underlying) * 8
            if abs(spot - anchor) >= max_drift:
                logger.warning(
                    "FO spot drift for %s: spot=%.0f anchor=%.0f — requesting stream restart",
                    underlying,
                    spot,
                    anchor,
                )
                self.redis_raw.set(REDIS_STREAM_RESTART_KEY, "1")
                return

    def _handle_tick(self, raw: dict[str, Any]) -> None:
        tick = parse_tick(raw)
        token = tick["token"]
        symbol = self._token_symbol_map.get(token)
        if not symbol:
            inst = self.scrip_service.get_by_token(token)
            symbol = inst.symbol if inst else token
            self._token_symbol_map[token] = symbol
        tick["symbol"] = symbol

        exchange_type = tick.get("exchange_type", 1)
        self.redis_bus.store_tick(exchange_type, token, tick)
        self.redis_bus.publish_tick(tick)

        completed = self.candle_builder.ingest(token, symbol, tick["ltp"], tick.get("volume", 0))
        for candle in completed:
            self.redis_bus.store_candle(token, candle["interval"], candle)
            self._persist_candle(candle)

        self.ticks_received += 1
        self.last_tick_at = datetime.now(timezone.utc)
        # Refresh status often so Redis TTL and connected flag stay aligned with live ticks.
        if self.ticks_received % 10 == 0:
            self.redis_bus.store_stream_status(self.status())

        if symbol.endswith("CE") or symbol.endswith("PE") or "FUT" in symbol:
            self._update_option_chain_snapshot(symbol, tick)

    def _persist_candle(self, candle: dict[str, Any]) -> None:
        db = SessionLocal()
        try:
            db.add(
                MarketCandle(
                    token=candle["token"],
                    symbol=candle["symbol"],
                    exchange="NSE",
                    interval=candle["interval"],
                    candle_ts=datetime.fromisoformat(candle["candle_ts"]),
                    open=candle["open"],
                    high=candle["high"],
                    low=candle["low"],
                    close=candle["close"],
                    volume=candle["volume"],
                    vwap=candle.get("vwap"),
                )
            )
            db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()

    def _update_option_chain_snapshot(self, symbol: str, tick: dict[str, Any]) -> None:
        underlying = "NIFTY" if "NIFTY" in symbol and "BANKNIFTY" not in symbol else "BANKNIFTY"
        chain = self.redis_bus.get_option_chain(underlying) or {
            "underlying": underlying,
            "expiry": "",
            "spot": 0,
            "rows": {},
            "total_ce_oi": 0,
            "total_pe_oi": 0,
        }
        existing_rows = chain.get("rows")
        if isinstance(existing_rows, dict):
            rows = existing_rows
        elif isinstance(existing_rows, list):
            rows = {
                row["symbol"]: row
                for row in existing_rows
                if isinstance(row, dict) and row.get("symbol")
            }
        else:
            rows = {}
        chain["rows"] = rows
        strike = parse_option_strike_symbol(symbol)
        rows[symbol] = {
            "symbol": symbol,
            "token": tick["token"],
            "ltp": tick["ltp"],
            "oi": tick.get("oi", 0),
            "volume": tick.get("volume", 0),
            **({"strike": strike} if strike is not None else {}),
        }
        total_ce_oi = sum(row["oi"] for key, row in rows.items() if key.endswith("CE"))
        total_pe_oi = sum(row["oi"] for key, row in rows.items() if key.endswith("PE"))
        chain["total_ce_oi"] = total_ce_oi
        chain["total_pe_oi"] = total_pe_oi
        chain["pcr"] = compute_pcr(total_ce_oi, total_pe_oi)
        self.redis_bus.store_option_chain(underlying, chain)

    async def _scanner_loop(self) -> None:
        while self._running:
            try:
                db = SessionLocal()
                try:
                    self.scanner.run_scan(db)
                    self._seed_option_chains()
                    await self._build_option_chain_metrics()
                    self._maybe_request_fo_resubscribe()
                finally:
                    db.close()
            except Exception:
                logger.exception("Scanner loop failed")
            await asyncio.sleep(30)

    async def _build_option_chain_metrics(self) -> None:
        for underlying in ("NIFTY", "BANKNIFTY"):
            chain = self.redis_bus.get_option_chain(underlying)
            if not chain:
                continue
            spot = float(chain.get("spot") or 0)
            if spot <= 0:
                spot = self._spot_for_underlying(underlying, 0.0)
            existing_rows = chain.get("rows") or {}
            if isinstance(existing_rows, list):
                source_rows: dict[str, Any] = {
                    row["symbol"]: row
                    for row in existing_rows
                    if isinstance(row, dict) and row.get("symbol")
                }
            elif isinstance(existing_rows, dict):
                source_rows = dict(existing_rows)
            else:
                source_rows = {}

            enriched: dict[str, Any] = {}
            for symbol, row in source_rows.items():
                strike = float(row.get("strike") or parse_option_strike_symbol(symbol) or 0.0)
                opt_type = "CE" if str(symbol).endswith("CE") else "PE"
                iv = 0.18
                greeks = (
                    black_scholes_greeks(spot, strike, 7 / 365, 0.07, iv, opt_type)
                    if spot > 0 and strike > 0
                    else None
                )
                enriched[symbol] = {
                    **row,
                    "strike": strike,
                    "option_type": opt_type,
                    "iv": greeks.iv if greeks else None,
                    "delta": greeks.delta if greeks else None,
                    "gamma": greeks.gamma if greeks else None,
                    "theta": greeks.theta if greeks else None,
                    "vega": greeks.vega if greeks else None,
                }
            payload = {
                "underlying": underlying,
                "expiry": chain.get("expiry", ""),
                "spot": spot,
                "pcr": chain.get("pcr"),
                "total_ce_oi": chain.get("total_ce_oi", 0),
                "total_pe_oi": chain.get("total_pe_oi", 0),
                "rows": enriched,
            }
            self.redis_bus.store_option_chain(underlying, payload)
            db = SessionLocal()
            try:
                db.add(
                    OptionChainSnapshot(
                        underlying=underlying,
                        expiry=chain.get("expiry", ""),
                        pcr=chain.get("pcr"),
                        total_ce_oi=chain.get("total_ce_oi", 0),
                        total_pe_oi=chain.get("total_pe_oi", 0),
                        payload=json.dumps(payload),
                    )
                )
                db.commit()
            except Exception:
                db.rollback()
            finally:
                db.close()

    async def fetch_historical_candles(
        self,
        db: Session,
        user_id: int,
        exchange: str,
        symboltoken: str,
        interval: str,
        fromdate: str,
        todate: str,
    ) -> dict[str, Any]:
        from trading_shared.broker.angel_one.schemas import CandleRequest
        from trading_shared.broker.gateway import BrokerGateway

        gateway = BrokerGateway(db, self.redis_raw)
        client = await gateway.get_client_for_user(user_id)
        api_interval = {
            "1m": "ONE_MINUTE",
            "3m": "THREE_MINUTE",
            "5m": "FIVE_MINUTE",
            "15m": "FIFTEEN_MINUTE",
            "1d": "ONE_DAY",
        }.get(interval, "ONE_MINUTE")
        return await client.get_candles(
            CandleRequest(
                exchange=exchange,
                symboltoken=symboltoken,
                interval=api_interval,
                fromdate=fromdate,
                todate=todate,
            ),
            tradingsymbol=symboltoken,
        )
