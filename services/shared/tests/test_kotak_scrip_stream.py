"""Tests for Kotak Neo scrip-master normalization and tick shaping."""

from trading_shared.broker.kotak_neo.scrip_master import (
    normalize_kotak_row,
    resolve_index_subscribe_token,
    resolve_tick_token,
    urls_from_scrip_master_response,
)
from trading_shared.market.analytics import parse_tick
from trading_shared.market.kotak_websocket_stream import (
    KotakNeoWebSocketStream,
    kotak_feed_to_angel_raw,
)


def test_normalize_kotak_equity_row():
    row = {
        "pSymbol": "2885",
        "pGroup": "EQ",
        "pExchSeg": "nse_cm",
        "pInstType": "",
        "pSymbolName": "RELIANCE",
        "pTrdSymbol": "RELIANCE-EQ",
        "iLotSize": "1",
        "dStrikePrice;": "-1",
    }
    out = normalize_kotak_row(row)
    assert out is not None
    assert out["token"] == "2885"
    assert out["symbol"] == "RELIANCE-EQ"
    assert out["exch_seg"] == "NSE"
    assert out["instrumenttype"] == ""


def test_normalize_kotak_index_row():
    row = {
        "pSymbol": "26000",
        "pGroup": "",
        "pExchSeg": "nse_cm",
        "pInstType": "",
        "pSymbolName": "NIFTY",
        "pTrdSymbol": "NIFTY",
        "iLotSize": "1",
        "dStrikePrice;": "-1",
    }
    out = normalize_kotak_row(row)
    assert out is not None
    assert out["token"] == "26000"
    assert out["name"] == "Nifty 50"
    assert out["symbol"] == "Nifty 50"
    assert out["instrumenttype"] == "AMXIDX"


def test_normalize_kotak_option_row():
    row = {
        "pSymbol": "74515",
        "pGroup": "XX",
        "pExchSeg": "nse_fo",
        "pInstType": "OPTIDX",
        "pSymbolName": "NIFTY",
        "pTrdSymbol": "NIFTY26SEP27400CE",
        "pScripRefKey": "NIFTY29SEP2627400.00CE",
        "pOptionType": "CE",
        "iLotSize": "65",
        "dStrikePrice;": "2.74e+06",
        "pExpiryDate": "1475159400",
    }
    out = normalize_kotak_row(row)
    assert out is not None
    assert out["token"] == "74515"
    assert out["exch_seg"] == "NFO"
    assert out["instrumenttype"] == "OPTIDX"
    assert out["expiry"] == "29SEP2026"
    assert out["strike"] == 2740000.0
    assert out["lotsize"] == 65


def test_urls_from_scrip_master_response():
    payload = {
        "filesPaths": [
            "https://example.com/nse_cm.csv",
            "https://example.com/nse_fo.csv",
            "https://example.com/bse_cm.csv",
        ]
    }
    urls = urls_from_scrip_master_response(payload)
    assert set(urls) == {"nse_cm", "nse_fo"}


def test_index_token_aliases():
    assert resolve_tick_token("Nifty 50") == "26000"
    assert resolve_index_subscribe_token("26000") == "Nifty 50"


def test_kotak_stock_tick_to_angel_parse():
    raw = kotak_feed_to_angel_raw(
        {
            "tk": "2885",
            "e": "nse_cm",
            "ltp": "1400.50",
            "op": "1390",
            "h": "1410",
            "lo": "1385",
            "c": "1395",
            "v": "1000",
            "oi": "0",
            "ap": "1400",
        }
    )
    assert raw is not None
    tick = parse_tick(raw)
    assert tick["token"] == "2885"
    assert tick["exchange_type"] == 1
    assert abs(tick["ltp"] - 1400.50) < 0.01


def test_kotak_index_tick_to_angel_parse():
    raw = kotak_feed_to_angel_raw(
        {
            "name": "if",
            "tk": "Nifty 50",
            "e": "nse_cm",
            "iv": "24500.25",
            "openingPrice": "24400",
            "highPrice": "24550",
            "lowPrice": "24380",
            "ic": "24490",
        }
    )
    assert raw is not None
    tick = parse_tick(raw)
    assert tick["token"] == "26000"
    assert abs(tick["ltp"] - 24500.25) < 0.01


def test_build_subscriptions_splits_index_and_stock():
    index_payload, stock_payload = KotakNeoWebSocketStream.build_subscriptions(
        index_tokens=["26000"],
        nse_cm_tokens=["2885"],
        nse_fo_tokens=["74515"],
        index_subscribe_names={"26000": "Nifty 50"},
    )
    assert index_payload == [{"instrument_token": "Nifty 50", "exchange_segment": "nse_cm"}]
    assert {"instrument_token": "2885", "exchange_segment": "nse_cm"} in stock_payload
    assert {"instrument_token": "74515", "exchange_segment": "nse_fo"} in stock_payload
