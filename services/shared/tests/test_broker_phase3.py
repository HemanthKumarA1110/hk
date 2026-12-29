"""Tests for Phase 3 broker-agnostic historical candles and gateway routing."""

from trading_shared.broker.historical import angel_shaped_candles, yahoo_ticker
from trading_shared.broker.angel_one.funds import parse_rms_funds
from trading_shared.broker.catalog import KOTAK_NEO, list_brokers


def test_yahoo_ticker_maps_indices_and_equity():
    assert yahoo_ticker("NIFTY") == "^NSEI"
    assert yahoo_ticker("BANKNIFTY") == "^NSEBANK"
    assert yahoo_ticker("RELIANCE-EQ") == "RELIANCE.NS"
    assert yahoo_ticker("NIFTY29SEP2627400CE") is None


def test_angel_shaped_candles_payload():
    payload = angel_shaped_candles([["2026-09-22T09:15:00", 1, 2, 0.5, 1.5, 100]])
    assert payload["status"] is True
    assert len(payload["data"]) == 1


def test_parse_rms_funds_accepts_kotak_cash_keys():
    parsed = parse_rms_funds({"status": True, "data": {"CashMarginAvailable": "125000.50"}})
    assert parsed["status"] is True
    assert parsed["data"]["availablecash"] == 125000.50


def test_parse_rms_funds_accepts_kotak_flat_net():
    """Kotak limits returns a flat payload with capitalized Net."""
    parsed = parse_rms_funds(
        {
            "stat": "Ok",
            "stCode": 200,
            "Net": "99071.15",
            "CollateralValue": "0",
            "MarginUsed": "1200",
        }
    )
    assert parsed["status"] is True
    assert parsed["data"]["availablecash"] == 99071.15


def test_parse_rms_funds_accepts_kotak_flat_net():
    """Kotak limits returns a flat payload with capitalized Net."""
    parsed = parse_rms_funds(
        {
            "stat": "Ok",
            "stCode": 200,
            "Net": "99071.15",
            "CollateralValue": "0",
            "MarginUsed": "1200",
        }
    )
    assert parsed["status"] is True
    assert parsed["data"]["availablecash"] == 99071.15


def test_kotak_still_supports_live_stream_and_orders():
    kotak = next(row for row in list_brokers() if row["id"] == KOTAK_NEO)
    assert kotak["supports_live_stream"] is True
    assert kotak["supports_orders"] is True


def test_kotak_api_error_exposes_status_code():
    from trading_shared.broker.kotak_neo.exceptions import KotakNeoAPIError

    exc = KotakNeoAPIError("denied", status_code=403)
    assert exc.status_code == 403
    assert str(exc) == "denied"
