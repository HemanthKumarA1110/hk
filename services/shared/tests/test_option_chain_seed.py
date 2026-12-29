"""Option chain seeding / classify_strikes smoke tests."""

from __future__ import annotations

from trading_shared.strategies.scalping_desk.engine import classify_strikes


def test_classify_strikes_from_dict_rows():
    chain = {
        "rows": {
            "NIFTY23SEP2623400CE": {
                "symbol": "NIFTY23SEP2623400CE",
                "strike": 23400,
                "ltp": 120.5,
                "oi": 10,
                "volume": 1,
            },
            "NIFTY23SEP2623400PE": {
                "symbol": "NIFTY23SEP2623400PE",
                "strike": 23400,
                "ltp": 95.0,
                "oi": 12,
                "volume": 2,
            },
            "NIFTY23SEP2623350CE": {
                "symbol": "NIFTY23SEP2623350CE",
                "strike": 23350,
                "ltp": 145.0,
                "oi": 8,
                "volume": 1,
            },
            "NIFTY23SEP2623450CE": {
                "symbol": "NIFTY23SEP2623450CE",
                "strike": 23450,
                "ltp": 100.0,
                "oi": 7,
                "volume": 1,
            },
            "NIFTY23SEP2623350PE": {
                "symbol": "NIFTY23SEP2623350PE",
                "strike": 23350,
                "ltp": 80.0,
                "oi": 9,
                "volume": 1,
            },
            "NIFTY23SEP2623450PE": {
                "symbol": "NIFTY23SEP2623450PE",
                "strike": 23450,
                "ltp": 110.0,
                "oi": 6,
                "volume": 1,
            },
        }
    }
    strikes = classify_strikes(chain, spot=23390)
    assert strikes["atm_ce"] is not None
    assert strikes["atm_pe"] is not None
    assert strikes["atm_ce"]["ltp"] == 120.5
    assert strikes["atm_ce"]["strike"] == 23400


def test_classify_strikes_empty_chain():
    strikes = classify_strikes({"rows": {}}, spot=23390)
    assert strikes["atm_ce"] is None
    assert strikes["atm_pe"] is None
