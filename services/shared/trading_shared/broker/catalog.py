"""Supported brokers and UI/auth field metadata."""

from __future__ import annotations

from typing import Any

ANGEL_ONE = "angel_one"
KOTAK_NEO = "kotak_neo"

SUPPORTED_BROKERS = (ANGEL_ONE, KOTAK_NEO)
DEFAULT_BROKER = ANGEL_ONE

BROKER_CATALOG: list[dict[str, Any]] = [
    {
        "id": ANGEL_ONE,
        "label": "Angel One",
        "short_label": "Angel",
        "auth_mode": "api_key_totp",
        "supports_live_stream": True,
        "supports_orders": True,
        "fields": [
            {
                "key": "api_key",
                "label": "API key",
                "type": "password",
                "required": True,
                "help": "SmartAPI key from the Angel One developer portal",
            },
            {
                "key": "client_code",
                "label": "Client code",
                "type": "text",
                "required": True,
                "help": "Angel One client / user ID",
            },
            {
                "key": "password",
                "label": "Broker password / PIN",
                "type": "password",
                "required": True,
                "help": "Trading PIN / password used with SmartAPI login",
            },
            {
                "key": "totp_secret",
                "label": "TOTP secret",
                "type": "password",
                "required": True,
                "help": "Base32 secret from the Angel One authenticator QR (not the 6-digit code)",
            },
        ],
    },
    {
        "id": KOTAK_NEO,
        "label": "Kotak Neo",
        "short_label": "Kotak",
        "auth_mode": "consumer_totp_mpin",
        "supports_live_stream": True,
        "supports_orders": True,
        "fields": [
            {
                "key": "api_key",
                "label": "Consumer / access token",
                "type": "password",
                "required": True,
                "help": "Token from Neo app → Invest → Trade API → API Dashboard",
            },
            {
                "key": "client_code",
                "label": "UCC (client code)",
                "type": "text",
                "required": True,
                "help": "Unique Client Code from your Neo profile",
            },
            {
                "key": "mobile_number",
                "label": "Mobile number",
                "type": "text",
                "required": True,
                "help": "Registered mobile with country code, e.g. +9198XXXXXXXX",
            },
            {
                "key": "password",
                "label": "MPIN",
                "type": "password",
                "required": True,
                "help": "6-digit Neo MPIN used for trade-token validation",
            },
            {
                "key": "totp_secret",
                "label": "TOTP secret",
                "type": "password",
                "required": True,
                "help": "Base32 secret from Neo TOTP registration (authenticator QR)",
            },
        ],
    },
]

_BROKER_BY_ID = {row["id"]: row for row in BROKER_CATALOG}


def normalize_broker_id(value: str | None) -> str:
    raw = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "angel": ANGEL_ONE,
        "angelone": ANGEL_ONE,
        "smartapi": ANGEL_ONE,
        "kotak": KOTAK_NEO,
        "neo": KOTAK_NEO,
        "kotakneo": KOTAK_NEO,
    }
    resolved = aliases.get(raw, raw)
    if resolved not in _BROKER_BY_ID:
        return DEFAULT_BROKER
    return resolved


def broker_meta(broker_id: str | None) -> dict[str, Any]:
    return dict(_BROKER_BY_ID[normalize_broker_id(broker_id)])


def list_brokers() -> list[dict[str, Any]]:
    return [dict(row) for row in BROKER_CATALOG]
