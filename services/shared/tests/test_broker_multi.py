"""Tests for multi-broker catalog and active-broker preference."""

from trading_shared.broker.active import get_active_broker, set_active_broker
from trading_shared.broker.catalog import (
    ANGEL_ONE,
    KOTAK_NEO,
    list_brokers,
    normalize_broker_id,
)
from trading_shared.schemas.broker import BrokerCredentialRequest, BrokerSelectRequest


class _FakeRedis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value):
        self.store[key] = value
        return True


def test_normalize_broker_aliases():
    assert normalize_broker_id("kotak") == KOTAK_NEO
    assert normalize_broker_id("Angel One") == ANGEL_ONE
    assert normalize_broker_id("unknown") == ANGEL_ONE


def test_list_brokers_includes_kotak():
    ids = {row["id"] for row in list_brokers()}
    assert ANGEL_ONE in ids
    assert KOTAK_NEO in ids
    kotak = next(row for row in list_brokers() if row["id"] == KOTAK_NEO)
    assert kotak["supports_live_stream"] is True


def test_active_broker_roundtrip():
    redis = _FakeRedis()
    assert get_active_broker(redis, 9) == ANGEL_ONE
    assert set_active_broker(redis, 9, "kotak_neo") == KOTAK_NEO
    assert get_active_broker(redis, 9) == KOTAK_NEO


def test_credential_request_accepts_mobile_for_kotak():
    payload = BrokerCredentialRequest(
        broker="kotak_neo",
        api_key="consumer-token-xx",
        client_code="U12345",
        password="123456",
        totp_secret="ABCDEFGHIJKLMNOP",
        mobile_number="+919876543210",
    )
    assert payload.broker == KOTAK_NEO
    assert payload.mobile_number == "+919876543210"


def test_select_request_normalizes():
    assert BrokerSelectRequest(broker="neo").broker == KOTAK_NEO


def test_credential_extras_survive_without_redis():
    """Kotak mobile must live on the credential row, not only in Redis."""
    from types import SimpleNamespace

    from trading_shared.broker.active import (
        decode_encrypted_extras_blob,
        encode_encrypted_extras_blob,
        get_credential_extras,
        set_credential_extras,
    )

    key = "phase1_dev_encryption_key_32chars"
    blob = encode_encrypted_extras_blob({"mobile_number": "+919876543210"}, key)
    decoded = decode_encrypted_extras_blob(blob, key)
    assert decoded["mobile_number"] == "+919876543210"

    cred = SimpleNamespace(encrypted_extras=None)

    # Bypass get_settings by writing through encode helpers used by set_credential_extras.
    from trading_shared.broker import active as active_mod

    original = active_mod.get_settings if hasattr(active_mod, "get_settings") else None

    class _Settings:
        ENCRYPTION_KEY = key

    # Patch get_settings inside active helpers
    import trading_shared.config as config_mod

    monkey_settings = _Settings()
    prev = config_mod.get_settings
    config_mod.get_settings = lambda: monkey_settings
    try:
        saved = set_credential_extras(cred, {"mobile_number": "+919876543210"}, merge=False)
        assert saved["mobile_number"] == "+919876543210"
        assert cred.encrypted_extras
        assert get_credential_extras(cred)["mobile_number"] == "+919876543210"
    finally:
        config_mod.get_settings = prev
        _ = original
