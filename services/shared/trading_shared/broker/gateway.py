"""Broker gateway — routes auth/orders to the user's active broker."""

from __future__ import annotations

import logging
from typing import Any

import redis
from sqlalchemy.orm import Session

from trading_shared.broker.active import get_active_broker, set_active_broker
from trading_shared.broker.angel_one.exceptions import AngelOneAPIError, AngelOneAuthError
from trading_shared.broker.angel_one.session_manager import AngelOneSessionManager
from trading_shared.broker.catalog import (
    ANGEL_ONE,
    KOTAK_NEO,
    list_brokers,
    normalize_broker_id,
)
from trading_shared.broker.kotak_neo.exceptions import KotakNeoAPIError, KotakNeoAuthError
from trading_shared.broker.kotak_neo.session_manager import KotakNeoSessionManager
from trading_shared.config import get_settings
from trading_shared.models import User

logger = logging.getLogger(__name__)


class BrokerAuthError(Exception):
    """Unified auth failure."""


class BrokerAPIError(Exception):
    """Unified API failure."""


class BrokerGateway:
    def __init__(self, db: Session, redis_client: redis.Redis | None = None):
        self.db = db
        self.settings = get_settings()
        self.redis = redis_client or redis.from_url(self.settings.REDIS_URL, decode_responses=True)
        self._angel = AngelOneSessionManager(db, self.redis)
        self._kotak = KotakNeoSessionManager(db, self.redis)

    def list_brokers(self) -> list[dict[str, Any]]:
        return list_brokers()

    def get_active_broker(self, user_id: int) -> str:
        return get_active_broker(self.redis, user_id)

    def set_active_broker(self, user_id: int, broker: str) -> str:
        previous = get_active_broker(self.redis, user_id)
        broker_id = set_active_broker(self.redis, user_id, broker)
        from trading_shared.market.scrip_master import REDIS_STREAM_BROKER_KEY, REDIS_STREAM_RESTART_KEY

        self.redis.set(REDIS_STREAM_BROKER_KEY, broker_id)
        if previous != broker_id:
            # Force market-data to rebuild subscriptions/scrip for the new broker.
            self.redis.set(REDIS_STREAM_RESTART_KEY, "1")
            try:
                from trading_shared.strategies.scalping_desk.capital_utilization import (
                    invalidate_scalping_capital_caches,
                )

                invalidate_scalping_capital_caches(self.redis, user_id)
            except Exception:
                logger.debug(
                    "Scalping capital invalidate failed user_id=%s broker=%s",
                    user_id,
                    broker_id,
                    exc_info=True,
                )
        return broker_id

    def _manager(self, broker: str | None = None, *, user_id: int | None = None):
        broker_id = normalize_broker_id(broker or (get_active_broker(self.redis, user_id) if user_id else None))
        if broker_id == KOTAK_NEO:
            return self._kotak, broker_id
        return self._angel, ANGEL_ONE

    def save_credentials(self, user: User, payload: Any, broker: str | None = None) -> dict:
        broker_id = normalize_broker_id(broker or getattr(payload, "broker", None) or self.get_active_broker(user.id))
        manager, broker_id = self._manager(broker_id)
        kwargs = {
            "api_key": getattr(payload, "api_key", None),
            "client_code": getattr(payload, "client_code", None),
            "password": getattr(payload, "password", None),
            "totp_secret": getattr(payload, "totp_secret", None),
        }
        if broker_id == KOTAK_NEO:
            kwargs["mobile_number"] = getattr(payload, "mobile_number", None)
        try:
            manager.save_broker_credential(user=user, **kwargs)
        except ValueError as exc:
            raise BrokerAuthError(str(exc)) from exc
        self.set_active_broker(user.id, broker_id)
        status = manager.get_connection_status(user.id)
        return {
            "status": "saved",
            "broker": broker_id,
            "credentials_configured": status.get("credentials_configured", True),
            "client_code": status.get("client_code"),
        }

    async def connect(self, user: User, broker: str | None = None) -> dict:
        manager, broker_id = self._manager(broker, user_id=user.id)
        self.set_active_broker(user.id, broker_id)
        try:
            result = await manager.connect_user(user.id, force=True)
            status = manager.get_connection_status(user.id)
            return {**status, **result, "broker": broker_id}
        except (AngelOneAuthError, KotakNeoAuthError) as exc:
            logger.error("Broker connect failed user_id=%s broker=%s: %s", user.id, broker_id, exc)
            manager.mark_session_stale(user.id, str(exc))
            status = manager.get_connection_status(user.id)
            return {**status, "connected": False, "error": str(exc), "broker": broker_id}

    async def disconnect(self, user: User, broker: str | None = None) -> dict:
        manager, broker_id = self._manager(broker, user_id=user.id)
        return await manager.disconnect_user(user.id)

    def status(self, user: User, broker: str | None = None) -> dict:
        active = self.get_active_broker(user.id)
        manager, broker_id = self._manager(broker or active, user_id=user.id)
        status = manager.get_connection_status(user.id)
        status["broker"] = broker_id
        status["active_broker"] = active
        status["available_brokers"] = self.list_brokers()
        status["broker_statuses"] = {}
        for row in self.list_brokers():
            m, bid = self._manager(row["id"])
            st = m.get_connection_status(user.id)
            status["broker_statuses"][bid] = {
                "credentials_configured": st.get("credentials_configured"),
                "connected": st.get("connected"),
            }
        return status

    async def get_client_for_user(self, user_id: int, broker: str | None = None):
        manager, _ = self._manager(broker, user_id=user_id)
        try:
            return await manager.get_client_for_user(user_id)
        except (AngelOneAuthError, KotakNeoAuthError) as exc:
            raise BrokerAuthError(str(exc)) from exc

    def is_session_stale(self, user_id: int, broker: str | None = None) -> bool:
        manager, _ = self._manager(broker, user_id=user_id)
        return manager.is_session_stale(user_id)

    def persist_client_session(self, user_id: int, client: Any, broker: str | None = None) -> None:
        manager, _ = self._manager(broker, user_id=user_id)
        if hasattr(manager, "persist_client_session"):
            manager.persist_client_session(user_id, client)

    def clear_session_stale(self, user_id: int, broker: str | None = None) -> None:
        manager, _ = self._manager(broker, user_id=user_id)
        manager.clear_session_stale(user_id)

    def mark_session_stale(self, user_id: int, reason: str = "", broker: str | None = None) -> None:
        manager, _ = self._manager(broker, user_id=user_id)
        manager.mark_session_stale(user_id, reason)

    @property
    def session_manager(self) -> AngelOneSessionManager:
        """Backward-compat for callers that still expect AngelOneSessionManager."""
        return self._angel


def translate_broker_error(exc: Exception) -> Exception:
    if isinstance(exc, (AngelOneAuthError, KotakNeoAuthError, BrokerAuthError)):
        return BrokerAuthError(str(exc))
    if isinstance(exc, (AngelOneAPIError, KotakNeoAPIError, BrokerAPIError)):
        return BrokerAPIError(str(exc))
    return exc
