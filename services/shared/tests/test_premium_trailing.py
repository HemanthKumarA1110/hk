"""Paper checks for the premium trailing stop. The stop never moves down."""

from trading_shared.strategies.scalping_desk.premium_trailing import update_premium_trail


def _step(trade, price, **kwargs):
    config = kwargs.pop("config", {})
    result = update_premium_trail(trade, price=price, config=config, **kwargs)
    return result["trade"], result


def test_initial_stop_holds_before_activation():
    trade, result = _step({"entry": 100, "strategy_id": "SCALP-BT-004", "option_symbol": "NIFTY", "qty": 65}, 95)
    assert trade["dynamic_initial_sl"] == 90
    assert trade["dynamic_sl"] == 90
    assert trade["trailing_active"] is False
    assert result["exit"] is False
    trade, result = _step(trade, 90)
    assert result["exit"] is True
    assert result["reason"] == "dynamic_trail_sl"


def test_activation_moves_stop_to_breakeven_and_never_down():
    trade, _ = _step({"entry": 100}, 110)
    assert trade["trailing_active"] is True
    assert trade["dynamic_sl"] >= 100
    armed = trade["dynamic_sl"]
    trade, _ = _step(trade, 120)
    raised = trade["dynamic_sl"]
    assert raised > armed
    trade, _ = _step(trade, 112)
    assert trade["dynamic_sl"] == raised
    assert trade["highest_premium"] == 120


def test_profit_lock_can_be_above_breakeven():
    trade, _ = _step({"entry": 100}, 110, config={"dynamic_trailing": {"profit_lock_pct": 5}})
    assert trade["dynamic_sl"] >= 105


def test_weak_momentum_uses_tighter_distance():
    strong, _ = _step(
        {"entry": 100},
        120,
        features={"close": 100, "vwap": 99, "ema9": 100, "ema20": 99, "rsi": 60, "volume_ratio": 1},
    )
    weak, _ = _step(
        {"entry": 100},
        120,
        features={"close": 100, "vwap": 101, "ema9": 99, "ema20": 100, "rsi": 40, "volume_ratio": 1},
    )
    assert weak["momentum_status"] == "weak"
    assert strong["momentum_status"] == "strong"
    assert weak["dynamic_sl"] > strong["dynamic_sl"]


def test_reversal_exits_without_assuming_the_fill_price():
    trade, _ = _step({"entry": 100}, 130)
    trade, result = _step(trade, trade["dynamic_sl"] - 1)
    assert result["exit"] is True
    assert "fill" not in result


def test_stale_price_does_not_exit_or_move_the_stop():
    trade, _ = _step({"entry": 100}, 110)
    held = trade["dynamic_sl"]
    trade, result = _step(trade, 50, stale=True)
    assert result["exit"] is False
    assert trade["dynamic_sl"] == held


def test_restart_keeps_the_ratchet():
    trade, _ = _step({"entry": 100, "dynamic_initial_sl": 90, "dynamic_sl": 110, "highest_premium": 120, "trailing_active": True}, 115)
    assert trade["dynamic_sl"] >= 110


def test_pending_exit_is_not_a_new_stop_update():
    trade, result = _step({"entry": 100, "dynamic_sl": 95, "exit_pending": True, "exit_pending_reason": "dynamic_trail_sl"}, 80)
    assert result["exit"] is True
    assert result["reason"] == "dynamic_trail_sl"
    assert not trade.get("trail_updates")


def test_points_atr_and_hybrid_modes():
    points, _ = _step({"entry": 100}, 120, config={"dynamic_trailing": {"method": "points", "trail_points": 6}})
    assert points["dynamic_sl"] >= 114
    atr, _ = _step({"entry": 100}, 120, config={"dynamic_trailing": {"method": "atr", "atr_multiplier": 2}}, premium_atr=3)
    assert atr["dynamic_sl"] >= 114
    hybrid, _ = _step({"entry": 100}, 120, config={"dynamic_trailing": {"method": "hybrid", "trail_pct": 8, "atr_multiplier": 1}}, premium_atr=1)
    assert hybrid["dynamic_sl"] >= 110.4
