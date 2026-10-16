"""Per-user active broker preference (Redis-backed)."""

from __future__ import annotations

import json
from typing import Any

from trading_shared.broker.catalog import DEFAULT_BROKER, normalize_broker_id

ACTIVE_BROKER_KEY = "broker:active:{user_id}"
EXTRA_CREDS_KEY = "broker:extra:{user_id}:{broker}"


def active_broker_key(user_id: int) -> str:
    return ACTIVE_BROKER_KEY.format(user_id=int(user_id))


def extra_creds_key(user_id: int, broker: str) -> str:
    return EXTRA_CREDS_KEY.format(user_id=int(user_id), broker=normalize_broker_id(broker))


def get_active_broker(redis_client: Any, user_id: int) -> str:
    try:
        raw = redis_client.get(active_broker_key(user_id))
    except Exception:
        return DEFAULT_BROKER
    return normalize_broker_id(raw)


def set_active_broker(redis_client: Any, user_id: int, broker: str) -> str:
    broker_id = normalize_broker_id(broker)
    redis_client.set(active_broker_key(user_id), broker_id)
    return broker_id


def decode_encrypted_extras_blob(blob: str | None, encryption_key: str) -> dict[str, str]:
    """Decrypt a Postgres/Redis extras JSON blob into plaintext fields."""
    from trading_shared.security.encryption import decrypt_value

    if not blob:
        return {}
    try:
        encrypted = json.loads(blob)
    except (TypeError, json.JSONDecodeError):
        return {}
    if not isinstance(encrypted, dict):
        return {}
    out: dict[str, str] = {}
    for field, value in encrypted.items():
        if value is None:
            continue
        try:
            out[str(field)] = decrypt_value(str(value), encryption_key)
        except Exception:
            continue
    return out


def encode_encrypted_extras_blob(extras: dict[str, str], encryption_key: str) -> str:
    from trading_shared.security.encryption import encrypt_value

    encrypted = {
        str(field): encrypt_value(str(val), encryption_key)
        for field, val in extras.items()
        if val is not None and str(val).strip()
    }
    return json.dumps(encrypted)


def get_credential_extras(cred: Any) -> dict[str, str]:
    """Load durable broker extras from BrokerCredential.encrypted_extras."""
    from trading_shared.config import get_settings

    return decode_encrypted_extras_blob(
        getattr(cred, "encrypted_extras", None),
        get_settings().ENCRYPTION_KEY,
    )


def set_credential_extras(
    cred: Any,
    extras: dict[str, str | None],
    *,
    merge: bool = True,
) -> dict[str, str]:
    """Persist broker extras on the credential row (source of truth)."""
    from trading_shared.config import get_settings

    key = get_settings().ENCRYPTION_KEY
    current = get_credential_extras(cred) if merge else {}
    for field, value in extras.items():
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        current[str(field)] = text
    cred.encrypted_extras = encode_encrypted_extras_blob(current, key) if current else None
    return current


def get_extra_credentials(redis_client: Any, user_id: int, broker: str) -> dict[str, str]:
    from trading_shared.config import get_settings

    try:
        blob = redis_client.get(extra_creds_key(user_id, broker))
    except Exception:
        return {}
    return decode_encrypted_extras_blob(blob, get_settings().ENCRYPTION_KEY)


def set_extra_credentials(
    redis_client: Any,
    user_id: int,
    broker: str,
    extras: dict[str, str | None],
    *,
    merge: bool = True,
) -> None:
    from trading_shared.config import get_settings

    key = get_settings().ENCRYPTION_KEY
    current = get_extra_credentials(redis_client, user_id, broker) if merge else {}
    for field, value in extras.items():
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        current[str(field)] = text
    redis_client.set(
        extra_creds_key(user_id, broker),
        encode_encrypted_extras_blob(current, key),
    )
