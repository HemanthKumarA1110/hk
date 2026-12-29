"""SCALP-AD-002 VWAP Bounce Nifty defaults."""

from trading_shared.strategies.scalping_desk.vwap_bounce_tuning import (
    VWAP_BOUNCE_NIFTY_DEFAULTS,
    VWAP_BOUNCE_NIFTY_LEGACY,
    merge_vwap_bounce_params,
)


def test_ad002_promoted_defaults():
    d = VWAP_BOUNCE_NIFTY_DEFAULTS
    assert d["vb_near_pct"] == 0.15
    assert d["vb_max_hold_bars"] == 8
    assert d["vb_candle_mode"] == "color"
    assert d["vb_close_loc_pct"] == 0.60


def test_ad002_legacy_is_pre_v29():
    leg = VWAP_BOUNCE_NIFTY_LEGACY
    assert leg["vb_near_pct"] == 0.20
    assert leg["vb_max_hold_bars"] == 12


def test_merge_nifty_defaults():
    merged = merge_vwap_bounce_params(None, "nifty50")
    assert merged["vb_near_pct"] == 0.15
    assert merged["vb_max_hold_bars"] == 8
