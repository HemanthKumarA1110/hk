import logging

import redis
from fastapi import HTTPException
from sqlalchemy.orm import Session

from trading_shared.broker.angel_one.exceptions import AngelOneAuthError, AngelOneAPIError
from trading_shared.broker.catalog import ANGEL_ONE, KOTAK_NEO
from trading_shared.broker.gateway import BrokerAuthError, BrokerGateway
from trading_shared.broker.kotak_neo.exceptions import KotakNeoAPIError, KotakNeoAuthError
from trading_shared.config import get_settings
from trading_shared.models import User
from trading_shared.schemas.broker import BrokerCredentialRequest

logger = logging.getLogger(__name__)


class BrokerAuthService:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()
        self.redis = redis.from_url(self.settings.REDIS_URL, decode_responses=True)
        self.gateway = BrokerGateway(db, self.redis)
        # Legacy alias — Angel-specific helpers still use this
        self.session_manager = self.gateway.session_manager

    def save_credentials(self, user: User, payload: BrokerCredentialRequest) -> dict:
        try:
            return self.gateway.save_credentials(user, payload, broker=payload.broker)
        except BrokerAuthError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def select_broker(self, user: User, broker: str) -> dict:
        active = self.gateway.set_active_broker(user.id, broker)
        return self.gateway.status(user, active)

    def list_brokers(self) -> dict:
        return {"brokers": self.gateway.list_brokers()}

    async def connect(self, user: User, broker: str | None = None) -> dict:
        return await self.gateway.connect(user, broker=broker)

    async def disconnect(self, user: User, broker: str | None = None) -> dict:
        return await self.gateway.disconnect(user, broker=broker)

    def status(self, user: User) -> dict:
        return self.gateway.status(user)

    async def profile(self, user: User) -> dict:
        client = await self.gateway.get_client_for_user(user.id)
        return await client.get_profile()

    async def funds(self, user: User) -> dict:
        from trading_shared.broker.angel_one.funds import parse_rms_funds

        broker = self.gateway.get_active_broker(user.id)
        if self.gateway.is_session_stale(user.id):
            return {
                "status": False,
                "message": "Session expired. Reconnect broker.",
                "data": {},
                "broker": broker,
            }

        try:
            client = await self.gateway.get_client_for_user(user.id)
            raw = await client.get_rms_limits()
            parsed = parse_rms_funds(raw if isinstance(raw, dict) else {"data": raw})
            if parsed.get("status"):
                self.gateway.persist_client_session(user.id, client)
                self.gateway.clear_session_stale(user.id)
                parsed["broker"] = broker
                return parsed

            message = (parsed.get("message") or "").lower()
            if "token" in message or "session" in message or "login" in message:
                if hasattr(client, "reset_smart_connect"):
                    client.reset_smart_connect()
                self.gateway.mark_session_stale(user.id, parsed.get("message") or "invalid_token")
                return {
                    "status": False,
                    "message": "Session expired. Reconnect broker.",
                    "data": {},
                    "broker": broker,
                }
            parsed["broker"] = broker
            return parsed
        except (AngelOneAuthError, KotakNeoAuthError, BrokerAuthError) as exc:
            logger.warning("RMS auth failed for user_id=%s: %s", user.id, exc)
            self.gateway.mark_session_stale(user.id, str(exc))
            return {
                "status": False,
                "message": "Session expired. Reconnect broker.",
                "data": {},
                "broker": broker,
            }
        except (AngelOneAPIError, KotakNeoAPIError) as exc:
            logger.warning("RMS failed for user_id=%s: %s", user.id, exc)
            message = str(exc)
            if "rate limit" in message.lower():
                return {
                    "status": False,
                    "message": message,
                    "data": {},
                }
            lower = message.lower()
            if any(token in lower for token in ("token", "session", "login", "unauthorized", "auth")):
                self.session_manager.mark_session_stale(user.id, message)
                return {
                    "status": False,
                    "message": "Session expired. Reconnect broker.",
                    "data": {},
                }
            return {
                "status": False,
                "message": message,
                "data": {},
            }
        except Exception as exc:
            logger.warning("RMS unexpected failure for user_id=%s: %s", user.id, exc)
            from trading_shared.broker.angel_one.client import normalize_angel_error

            message = normalize_angel_error(str(exc))
            if "rate limit" in message.lower():
                return {"status": False, "message": message, "data": {}}
            lower = message.lower()
            if any(token in lower for token in ("token", "session", "login", "unauthorized", "auth")):
                self.session_manager.mark_session_stale(user.id, message)
                return {
                    "status": False,
                    "message": "Session expired. Reconnect broker.",
                    "data": {},
                }
            return {"status": False, "message": message, "data": {}}

    async def holdings(self, user: User) -> dict:
        client = await self.gateway.get_client_for_user(user.id)
        return await client.get_holdings()

    async def positions(self, user: User) -> dict:
        client = await self.gateway.get_client_for_user(user.id)
        return await client.get_positions()

    async def account_snapshot(self, user: User) -> dict:
        from datetime import datetime, timezone

        from trading_shared.broker.angel_one.account_snapshot import (
            normalize_holdings,
            normalize_orders,
            normalize_positions,
            normalize_trades,
        )
        from trading_shared.broker.catalog import ANGEL_ONE

        status = self.gateway.status(user)
        broker = status.get("active_broker") or ANGEL_ONE
        if not status.get("connected") and not status.get("credentials_configured"):
            return {
                "connected": False,
                "message": "Broker not connected. Save credentials and connect to load account data.",
                "orders": [],
                "positions": [],
                "holdings": [],
                "trades": [],
                "broker": broker,
            }

        try:
            client = await self.gateway.get_client_for_user(user.id)
            if broker != ANGEL_ONE:
                positions_resp = await client.get_positions()
                holdings_resp = await client.get_holdings()
                positions_raw = positions_resp.get("data") if isinstance(positions_resp, dict) else []
                holdings_raw = holdings_resp.get("data") if isinstance(holdings_resp, dict) else []
                return {
                    "connected": True,
                    "message": "Kotak Neo snapshot (positions/holdings)",
                    "orders": [],
                    "positions": positions_raw if isinstance(positions_raw, list) else [],
                    "holdings": holdings_raw if isinstance(holdings_raw, list) else [],
                    "trades": [],
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "broker": broker,
                }
            orders_resp = await client.get_order_book()
            trades_resp = await client.get_trade_book()
            positions_resp = await client.get_positions()
            holdings_resp = await client.get_holdings()

            orders_raw = orders_resp.get("data") if isinstance(orders_resp, dict) else []
            trades_raw = trades_resp.get("data") if isinstance(trades_resp, dict) else []
            positions_raw = positions_resp.get("data") if isinstance(positions_resp, dict) else []
            holdings_raw = holdings_resp.get("data") if isinstance(holdings_resp, dict) else []

            return {
                "connected": True,
                "message": orders_resp.get("message") if isinstance(orders_resp, dict) else None,
                "orders": normalize_orders(orders_raw if isinstance(orders_raw, list) else []),
                "positions": normalize_positions(positions_raw if isinstance(positions_raw, list) else []),
                "holdings": normalize_holdings(holdings_raw if isinstance(holdings_raw, list) else []),
                "trades": normalize_trades(trades_raw if isinstance(trades_raw, list) else []),
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "broker": broker,
            }
        except (AngelOneAuthError, KotakNeoAuthError, BrokerAuthError) as exc:
            logger.warning("Account snapshot failed for user_id=%s: %s", user.id, exc)
            self.gateway.mark_session_stale(user.id, str(exc))
            return {
                "connected": False,
                "message": str(exc),
                "orders": [],
                "positions": [],
                "holdings": [],
                "trades": [],
                "broker": broker,
            }
        except (AngelOneAPIError, KotakNeoAPIError) as exc:
            logger.warning("Angel One account snapshot API error user_id=%s: %s", user.id, exc)
            message = str(exc)
            if "rate limit" in message.lower():
                return {
                    "connected": True,
                    "message": message,
                    "orders": [],
                    "positions": [],
                    "holdings": [],
                    "trades": [],
                }
            return {
                "connected": False,
                "message": message,
                "orders": [],
                "positions": [],
                "holdings": [],
                "trades": [],
            }
        except Exception as exc:
            from trading_shared.broker.angel_one.client import normalize_angel_error

            message = normalize_angel_error(str(exc))
            logger.warning("Angel One account snapshot failed user_id=%s: %s", user.id, message)
            return {
                "connected": False,
                "message": message,
                "orders": [],
                "positions": [],
                "holdings": [],
                "trades": [],
            }

    async def reports(self, user: User) -> dict:
        """Fetch Reports & Statements data available via Angel One SmartAPI."""
        from trading_shared.broker.angel_one.reports import (
            build_charge_orders_from_trades,
            build_reports_payload,
            empty_reports_payload,
        )

        status = self.session_manager.get_connection_status(user.id)
        if not status.get("connected") and not status.get("credentials_configured"):
            return empty_reports_payload(
                connected=False,
                message="Broker not connected. Connect Angel One to load reports.",
            )
        if self.session_manager.is_session_stale(user.id):
            return empty_reports_payload(
                connected=False,
                message="Session expired. Reconnect broker.",
            )

        try:
            client = await self.session_manager.get_client_for_user(user.id)
            orders_resp = await client.get_order_book()
            trades_resp = await client.get_trade_book()
            positions_resp = await client.get_positions()
            try:
                holdings_resp = await client.get_all_holdings()
            except AngelOneAPIError:
                holdings_resp = await client.get_holdings()
            funds_resp = await client.get_rms_limits()

            trades_raw = trades_resp.get("data") if isinstance(trades_resp, dict) else []
            if not isinstance(trades_raw, list):
                trades_raw = []
            charge_orders = build_charge_orders_from_trades(trades_raw)
            charges_resp = None
            charges_error = None
            if charge_orders:
                try:
                    # Angel caps batch size; estimate in chunks of 20.
                    summaries: list[dict] = []
                    charge_rows: list[dict] = []
                    for i in range(0, len(charge_orders), 20):
                        chunk = charge_orders[i : i + 20]
                        part = await client.estimate_charges(chunk)
                        data = part.get("data") if isinstance(part, dict) else None
                        if isinstance(data, dict):
                            if isinstance(data.get("summary"), dict):
                                summaries.append(data["summary"])
                            rows = data.get("charges")
                            if isinstance(rows, list):
                                charge_rows.extend(r for r in rows if isinstance(r, dict))
                    if summaries or charge_rows:
                        total_charges = sum(float(s.get("total_charges") or 0) for s in summaries)
                        trade_value = sum(float(s.get("trade_value") or 0) for s in summaries)
                        charges_resp = {
                            "status": True,
                            "data": {
                                "summary": {
                                    "total_charges": total_charges,
                                    "trade_value": trade_value,
                                    "breakup": (summaries[0] or {}).get("breakup") if summaries else [],
                                },
                                "charges": charge_rows,
                            },
                        }
                except AngelOneAPIError as exc:
                    charges_error = str(exc)
            else:
                charges_error = (
                    "No trades with symbol token available to estimate charges for today."
                    if not trades_raw
                    else "Trade rows missing symbol token; charge estimate skipped."
                )

            self.session_manager.persist_client_session(user.id, client)
            self.session_manager.clear_session_stale(user.id)
            return build_reports_payload(
                orders_resp=orders_resp if isinstance(orders_resp, dict) else {},
                trades_resp=trades_resp if isinstance(trades_resp, dict) else {},
                positions_resp=positions_resp if isinstance(positions_resp, dict) else {},
                holdings_resp=holdings_resp if isinstance(holdings_resp, dict) else {},
                funds_resp=funds_resp if isinstance(funds_resp, dict) else {},
                charges_resp=charges_resp,
                charges_error=charges_error,
            )
        except AngelOneAuthError as exc:
            logger.warning("Reports auth failed for user_id=%s: %s", user.id, exc)
            self.session_manager.mark_session_stale(user.id, str(exc))
            return empty_reports_payload(connected=False, message=str(exc))
        except AngelOneAPIError as exc:
            logger.warning("Reports API error for user_id=%s: %s", user.id, exc)
            message = str(exc)
            if "rate limit" in message.lower():
                payload = empty_reports_payload(connected=True, message=message)
                return payload
            return empty_reports_payload(connected=False, message=message)
        except Exception as exc:
            from trading_shared.broker.angel_one.client import normalize_angel_error

            message = normalize_angel_error(str(exc))
            logger.warning("Reports unexpected failure user_id=%s: %s", user.id, message)
            return empty_reports_payload(connected=False, message=message)

    async def cancel_order(self, user: User, order_id: str, variety: str = "NORMAL") -> dict:
        from trading_shared.broker.angel_one.orders import normalize_cancel_variety
        from trading_shared.broker.angel_one.schemas import CancelOrderRequest

        cancel_variety = normalize_cancel_variety(variety)
        try:
            client = await self.session_manager.get_client_for_user(user.id)
            response = await client.cancel_order(
                CancelOrderRequest(variety=cancel_variety, orderid=order_id)
            )
            return {
                "status": "cancelled",
                "order_id": order_id,
                "message": response.get("message") if isinstance(response, dict) else "Order cancelled",
            }
        except AngelOneAuthError as exc:
            self.session_manager.mark_session_stale(user.id, str(exc))
            raise
        except AngelOneAPIError:
            raise

    async def connect_with_env_credentials(self) -> dict:
        """System-level broker connection using environment credentials."""
        if not all([self.settings.ANGEL_API_KEY, self.settings.ANGEL_CLIENT_CODE, self.settings.ANGEL_PASSWORD]):
            return {"connected": False, "error": "Angel One env credentials not configured"}

        from trading_shared.broker.angel_one.client import AngelOneClient

        client = AngelOneClient(
            api_key=self.settings.ANGEL_API_KEY,
            client_code=self.settings.ANGEL_CLIENT_CODE,
            password=self.settings.ANGEL_PASSWORD,
            totp_secret=self.settings.ANGEL_TOTP_SECRET,
            client_local_ip=self.settings.ANGEL_CLIENT_LOCAL_IP,
            client_public_ip=self.settings.ANGEL_CLIENT_PUBLIC_IP,
            mac_address=self.settings.ANGEL_MAC_ADDRESS,
        )
        try:
            logger.info("Angel One system connect starting for client_code=%s", self.settings.ANGEL_CLIENT_CODE)
            result = await client.login()
            await client.verify_session()
            logger.info(
                "Angel One system connect succeeded for client_code=%s expires_at=%s",
                result.get("client_code"),
                result.get("expires_at"),
            )
            self.redis.setex("angel_one:system:session", 3600 * 8, client.to_cache_blob())
            return {"connected": True, **result}
        except (AngelOneAuthError, AngelOneAPIError) as exc:
            logger.error("Angel One system connect failed: %s", exc)
            return {"connected": False, "error": str(exc)}
