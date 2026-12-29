"""Long PE index stop must fire when the index rises, not when it falls."""

from trading_shared.strategies.scalping_desk.engine import (
    index_exit_respects_premium,
    should_exit_index,
)


def test_put_index_drop_is_not_a_stop():
    hit, reason = should_exit_index(
        "PUT",
        spot=25640.0,
        entry_spot=25650.0,
        target_pts=20.0,
        stop_pts=8.0,
    )
    assert hit is False
    assert reason == ""


def test_put_index_rise_is_a_stop():
    hit, reason = should_exit_index(
        "PUT",
        spot=25660.0,
        entry_spot=25650.0,
        target_pts=20.0,
        stop_pts=8.0,
    )
    assert hit is True
    assert reason == "stoploss_hit"


def test_put_index_drop_to_target():
    hit, reason = should_exit_index(
        "PUT",
        spot=25630.0,
        entry_spot=25650.0,
        target_pts=20.0,
        stop_pts=8.0,
    )
    assert hit is True
    assert reason == "target_hit"


def test_live_premium_blocks_index_stop_and_target():
    # 8 Dec NIFTY 26000CE: premium 52.75 vs stop 41.27, index dip labeled stoploss_hit.
    hit, reason = index_exit_respects_premium(True, "stoploss_hit", 52.75)
    assert hit is False
    assert reason == ""
    hit, reason = index_exit_respects_premium(True, "target_hit", 222.3)
    assert hit is False
    assert reason == ""


def test_time_exit_still_applies_when_premium_is_known():
    hit, reason = index_exit_respects_premium(True, "time_exit", 956.0)
    assert hit is True
    assert reason == "time_exit"


def test_index_stop_remains_when_premium_is_missing():
    hit, reason = index_exit_respects_premium(True, "stoploss_hit", 0.0)
    assert hit is True
    assert reason == "stoploss_hit"
