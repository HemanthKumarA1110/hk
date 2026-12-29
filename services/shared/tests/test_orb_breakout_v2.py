"""SCALP-BT-004 V2 ATR / filter helpers."""

from trading_shared.strategies.scalping_desk.orb_breakout_tuning import (
    ORB_BREAKOUT_NIFTY_DEFAULTS,
    ORB_BREAKOUT_NIFTY_V2,
    merge_orb_params,
)


def test_promoted_defaults_match_v2_alias():
    v2 = ORB_BREAKOUT_NIFTY_V2
    assert v2["orb_or_range_min"] == 55.0
    assert v2["orb_or_range_max"] == 85.0
    assert v2["orb_buffer_pct"] == 1.25e-4
    assert v2["orb_require_ema_slope"] is True
    assert v2["orb_min_body_pct"] == 0.4
    assert v2["orb_stop_pts"] == 7.0
    assert v2["orb_target_pts"] == 14.0
    assert v2["orb_max_hold_bars"] == 8
    assert v2["orb_momentum_atr_mult"] == 0.35


def test_live_defaults_are_promoted_set():
    v1 = ORB_BREAKOUT_NIFTY_DEFAULTS
    assert v1["orb_or_range_min"] == 55.0
    assert v1["orb_stop_pts"] == 7.0
    assert v1["orb_require_ema_slope"] is True
    assert v1["orb_require_vwap"] is False


def test_merge_preserves_v2_nested():
    merged = merge_orb_params({"orb_breakout": dict(ORB_BREAKOUT_NIFTY_V2)}, "nifty50")
    assert merged["orb_stop_pts"] == 7.0
    assert merged["orb_require_ema_slope"] is True
