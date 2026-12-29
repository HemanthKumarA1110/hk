"""Redis-backed Kotak Neo session manager."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import redis
from sqlalchemy.orm import Session

from trading_shared.broker.active import (
    get_credential_extras,
    get_extra_credentials,
    set_credential_extras,
    set_extra_credentials,
)
from trading_shared.broker.catalog import KOTAK_NEO
from trading_shared.broker.kotak_neo.client import KotakNeoClient
from trading_shared.broker.kotak_neo.exceptions import KotakNeoAPIError, KotakNeoAuthError
from trading_shared.config import get_settings
from trading_shared.models import BrokerCredential, BrokerSession, User
from trading_shared.security.encryption import decrypt_value, encrypt_value

logger = logging.getLogger(__name__)


class KotakNeoSessionManager:
    CACHE_PREFIX = "kotak_neo:session:"
    LOGIN_COOLDOWN_PREFIX = "kotak_neo:login_cooldown:"
    SESSION_STALE_PREFIX = "kotak_neo:session_stale:"
    LOGIN_COOLDOWN_SECONDS = 120
    BROKER_NAME = KOTAK_NEO

    def __init__(self, db: Session, redis_client: redis.Redis | None = None):
        self.db = db
        self.settings = get_settings()
        self.redis = redis_client or redis.from_url(self.settings.REDIS_URL, decode_responses=True)

    def _cache_key(self, user_id: int) -> str:
        return f"{self.CACHE_PREFIX}{user_id}"

    def _persist_extras(self, cred: BrokerCredential, extras: dict[str, str | None], *, merge: bool = True) -> dict[str, str]:
        """Write extras to Postgres (durable) and mirror into Redis (hot cache)."""
        saved = set_credential_extras(cred, extras, merge=merge)
        if saved:
            set_extra_credentials(
                self.redis,
                cred.user_id,
                self.BROKER_NAME,
                {k: v for k, v in saved.items()},
                merge=False,
            )
        return saved

    def _decrypt_credentials(self, cred: BrokerCredential) -> dict[str, str]:
        key = self.settings.ENCRYPTION_KEY
        # Postgres is source of truth; Redis is a warm cache (lost on container recreate).
        extras = get_credential_extras(cred)
        if not extras.get("mobile_number"):
            redis_extras = get_extra_credentials(self.redis, cred.user_id, self.BROKER_NAME)
            if redis_extras.get("mobile_number"):
                extras = self._persist_extras(cred, redis_extras, merge=True)
                self.db.commit()
        elif not get_extra_credentials(self.redis, cred.user_id, self.BROKER_NAME).get("mobile_number"):
            # Warm Redis after a restart so other readers stay in sync.
            set_extra_credentials(
                self.redis,
                cred.user_id,
                self.BROKER_NAME,
                extras,
                merge=False,
            )
        return {
            "api_key": decrypt_value(cred.encrypted_api_key, key),
            "client_code": decrypt_value(cred.encrypted_client_code, key),
            "password": decrypt_value(cred.encrypted_password, key),
            "totp_secret": decrypt_value(cred.encrypted_totp_secret, key),
            "mobile_number": extras.get("mobile_number") or "",
        }

    def _build_client(self, creds: dict[str, str]) -> KotakNeoClient:
        return KotakNeoClient(
            consumer_key=creds["api_key"],
            ucc=creds["client_code"],
            mobile_number=creds.get("mobile_number") or "",
            mpin=creds["password"],
            totp_secret=creds["totp_secret"],
        )

    def get_broker_credential(self, user_id: int) -> BrokerCredential | None:
        return (
            self.db.query(BrokerCredential)
            .filter(
                BrokerCredential.user_id == user_id,
                BrokerCredential.broker_name == self.BROKER_NAME,
                BrokerCredential.is_active.is_(True),
            )
            .first()
        )

    def save_broker_credential(
        self,
        user: User,
        api_key: str | None = None,
        client_code: str | None = None,
        password: str | None = None,
        totp_secret: str | None = None,
        mobile_number: str | None = None,
    ) -> BrokerCredential:
        key = self.settings.ENCRYPTION_KEY
        existing = self.get_broker_credential(user.id)

        if existing:
            current = self._decrypt_credentials(existing)
            merged_api_key = (api_key or "").strip() or current["api_key"]
            merged_client_code = (client_code or "").strip() or current["client_code"]
            merged_password = password if password not in (None, "") else current["password"]
            raw_totp = (totp_secret or "").replace(" ", "").strip().upper()
            merged_totp = raw_totp or current["totp_secret"]
            merged_mobile = (mobile_number or "").strip() or current.get("mobile_number") or ""

            existing.encrypted_api_key = encrypt_value(merged_api_key, key)
            existing.encrypted_client_code = encrypt_value(merged_client_code, key)
            existing.encrypted_password = encrypt_value(merged_password, key)
            existing.encrypted_totp_secret = encrypt_value(merged_totp, key)
            existing.is_active = True
            cred = existing
            if merged_mobile:
                self._persist_extras(cred, {"mobile_number": merged_mobile}, merge=True)
        else:
            missing = [
                name
                for name, value in (
                    ("api_key", api_key),
                    ("client_code", client_code),
                    ("password", password),
                    ("totp_secret", totp_secret),
                    ("mobile_number", mobile_number),
                )
                if not (value or "").strip()
            ]
            if missing:
                raise ValueError(
                    "First-time Kotak Neo setup requires all fields: " + ", ".join(missing)
                )
            normalized_totp = (totp_secret or "").replace(" ", "").strip().upper()
            cred = BrokerCredential(
                user_id=user.id,
                broker_name=self.BROKER_NAME,
                encrypted_api_key=encrypt_value((api_key or "").strip(), key),
                encrypted_client_code=encrypt_value((client_code or "").strip(), key),
                encrypted_password=encrypt_value(password or "", key),
                encrypted_totp_secret=encrypt_value(normalized_totp, key),
            )
            self.db.add(cred)
            self.db.flush()
            self._persist_extras(
                cred,
                {"mobile_number": (mobile_number or "").strip()},
                merge=False,
            )
        self.db.commit()
        self.db.refresh(cred)
        return cred

    async def connect_user(self, user_id: int, *, force: bool = False) -> dict:
        cooldown_key = f"{self.LOGIN_COOLDOWN_PREFIX}{user_id}"
        stale_key = f"{self.SESSION_STALE_PREFIX}{user_id}"
        if force:
            self.redis.delete(cooldown_key)
            self.redis.delete(stale_key)
        elif self.redis.get(cooldown_key):
            ttl = max(int(self.redis.ttl(cooldown_key) or 0), 60)
            raise KotakNeoAuthError(
                f"Kotak Neo login rate limited. Wait about {ttl} seconds, then reconnect."
            )

        cred = self.get_broker_credential(user_id)
        if not cred:
            raise KotakNeoAuthError("Kotak Neo credentials not configured")

        creds = self._decrypt_credentials(cred)
        if not creds.get("mobile_number"):
            raise KotakNeoAuthError(
                "Mobile number is missing from saved Kotak Neo credentials. "
                "Open Account → Change credentials and enter mobile once — it is now stored with your other secrets."
            )

        client = self._build_client(creds)
        try:
            login_result = await client.login()
            await client.verify_session()
        except (KotakNeoAuthError, KotakNeoAPIError) as exc:
            message = str(exc).lower()
            if "rate" in message:
                self.redis.setex(cooldown_key, self.LOGIN_COOLDOWN_SECONDS, "1")
            self.mark_session_stale(user_id, str(exc))
            raise

        self.redis.delete(cooldown_key)
        self.redis.delete(stale_key)
        self.persist_client_session(user_id, client, login_result)
        return {
            "connected": True,
            "client_code": login_result["client_code"],
            "feed_token": None,
            "expires_at": login_result.get("expires_at"),
            "broker": self.BROKER_NAME,
        }

    def persist_client_session(
        self, user_id: int, client: KotakNeoClient, login_result: dict | None = None
    ) -> BrokerSession:
        login_result = login_result or {
            "client_code": client.client_code,
            "jwt_token": client.jwt_token or "",
            "refresh_token": client.refresh_token or "",
            "feed_token": None,
            "expires_at": None,
        }
        self.db.query(BrokerSession).filter(
            BrokerSession.user_id == user_id,
            BrokerSession.broker_name == self.BROKER_NAME,
        ).update({"is_active": False})

        expires_at = None
        if login_result.get("expires_at"):
            expires_at = datetime.fromisoformat(str(login_result["expires_at"]))

        session = BrokerSession(
            user_id=user_id,
            broker_name=self.BROKER_NAME,
            jwt_token=str(login_result.get("jwt_token") or ""),
            refresh_token=str(login_result.get("refresh_token") or ""),
            feed_token=login_result.get("feed_token"),
            client_code=str(login_result.get("client_code") or client.client_code),
            expires_at=expires_at,
            is_active=True,
        )
        self.db.add(session)
        self.db.commit()
        self.db.refresh(session)
        self.redis.setex(self._cache_key(user_id), 3600 * 8, client.cache_blob())
        system_blob = json.loads(client.cache_blob())
        system_blob["user_id"] = user_id
        system_blob["broker"] = self.BROKER_NAME
        cred = self.get_broker_credential(user_id)
        if cred:
            system_blob["api_key"] = self._decrypt_credentials(cred)["api_key"]
        self.redis.setex("kotak_neo:system:session", 3600 * 8, json.dumps(system_blob))
        from trading_shared.market.scrip_master import REDIS_STREAM_BROKER_KEY, REDIS_STREAM_RESTART_KEY

        self.redis.set(REDIS_STREAM_BROKER_KEY, self.BROKER_NAME)
        self.redis.set(REDIS_STREAM_RESTART_KEY, "1")
        return session

    async def get_client_for_user(self, user_id: int) -> KotakNeoClient:
        cred = self.get_broker_credential(user_id)
        if not cred:
            raise KotakNeoAuthError("Kotak Neo credentials not configured")
        if self.is_session_stale(user_id) or not self.redis.get(self._cache_key(user_id)):
            await self.connect_user(user_id, force=True)
            cred = self.get_broker_credential(user_id)
            if not cred:
                raise KotakNeoAuthError("Kotak Neo credentials not configured")
        creds = self._decrypt_credentials(cred)
        if not creds.get("mobile_number"):
            raise KotakNeoAuthError(
                "Mobile number is missing from saved Kotak Neo credentials. "
                "Open Account → Change credentials and enter mobile once — it is now stored with your other secrets."
            )
        client = self._build_client(creds)
        # Neo SDK keeps session on the instance; always refresh login for safety.
        login_result = await client.login()
        self.persist_client_session(user_id, client, login_result)
        self.clear_session_stale(user_id)
        return client

    async def disconnect_user(self, user_id: int) -> dict:
        self.redis.delete(self._cache_key(user_id))
        self.redis.delete(f"{self.SESSION_STALE_PREFIX}{user_id}")
        blob = self.redis.get("kotak_neo:system:session")
        if blob:
            try:
                payload = json.loads(blob)
                if int(payload.get("user_id") or 0) == int(user_id):
                    self.redis.delete("kotak_neo:system:session")
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        self.db.query(BrokerSession).filter(
            BrokerSession.user_id == user_id,
            BrokerSession.broker_name == self.BROKER_NAME,
        ).update({"is_active": False})
        self.db.commit()
        return {"disconnected": True, "broker": self.BROKER_NAME}

    def mark_session_stale(self, user_id: int, reason: str = "") -> None:
        self.redis.setex(f"{self.SESSION_STALE_PREFIX}{user_id}", 3600, reason or "1")

    def clear_session_stale(self, user_id: int) -> None:
        self.redis.delete(f"{self.SESSION_STALE_PREFIX}{user_id}")

    def is_session_stale(self, user_id: int) -> bool:
        return bool(self.redis.get(f"{self.SESSION_STALE_PREFIX}{user_id}"))

    def get_connection_status(self, user_id: int) -> dict:
        cred = self.get_broker_credential(user_id)
        session = (
            self.db.query(BrokerSession)
            .filter(
                BrokerSession.user_id == user_id,
                BrokerSession.broker_name == self.BROKER_NAME,
                BrokerSession.is_active.is_(True),
            )
            .order_by(BrokerSession.id.desc())
            .first()
        )
        cached = bool(self.redis.get(self._cache_key(user_id)))
        stale = self.is_session_stale(user_id)
        client_code = None
        if cred:
            try:
                client_code = self._decrypt_credentials(cred).get("client_code")
            except Exception:
                client_code = None
        if session and session.client_code:
            client_code = session.client_code
        connected = bool(session) and cached and not stale
        return {
            "connected": connected,
            "credentials_configured": bool(cred),
            "session_valid": connected,
            "needs_reconnect": bool(cred) and (stale or not connected),
            "client_code": client_code,
            "feed_token_available": True,  # Neo HSM uses trade session (no separate feed token)
            "expires_at": session.expires_at.isoformat() if session and session.expires_at else None,
            "cached_in_redis": cached,
            "broker": self.BROKER_NAME,
            "error": self.redis.get(f"{self.SESSION_STALE_PREFIX}{user_id}") if stale else None,
        }
