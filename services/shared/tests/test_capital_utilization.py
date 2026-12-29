from trading_shared.strategies.scalping_desk.capital_utilization import (
    apply_broker_capital_to_config,
    backtest_index_trade_pnl,
    compute_utilization_lots,
    ensure_session_capital,
    is_index_scalp_desk,
)


def test_index_scalp_keys():
    assert is_index_scalp_desk("nifty50")
    assert is_index_scalp_desk("banknifty")
    assert not is_index_scalp_desk("reliance")


def test_session_capital_t_plus_one_profits():
    from trading_shared.strategies.scalping_desk.daily_stop import trading_day_key

    state = {"trading_day": trading_day_key(), "daily_pnl": 2500}
    config = {"capital": 100_000, "auto_capital_from_broker": False, "capital_utilization_pct": 1.0}
    state, info = ensure_session_capital(state, config)
    assert info["session_start_capital"] == 100_000
    assert info["deployable_capital"] == 100_000


def test_session_capital_loss_reduces_deployable():
    from trading_shared.strategies.scalping_desk.daily_stop import trading_day_key

    state = {
        "trading_day": trading_day_key(),
        "session_start_capital": 100_000,
        "session_capital_source": "manual",
        "daily_pnl": -2000,
    }
    config = {"capital": 100_000, "capital_utilization_pct": 1.0}
    _, info = ensure_session_capital(state, config)
    assert info["deployable_capital"] == 98_000


def test_utilization_lots_full_capital():
    out = compute_utilization_lots(
        "nifty50",
        100_000,
        120,
        config={"max_trades_per_day": 3, "max_lots_per_trade": 0},
        state={"trades_today": 0, "session_start_capital": 100_000},
    )
    assert out["action"] == "TRADE"
    # Uncapped by capital would be 12; default instrument cap is 9 (freeze/lot).
    assert out["lots"] == 9
    assert out["max_lots_applied"] == 9


def test_utilization_rejects_bogus_premium():
    out = compute_utilization_lots(
        "banknifty",
        500_000,
        1.0,
        config={"max_trades_per_day": 3},
        state={"trades_today": 0, "session_start_capital": 500_000},
    )
    assert out["action"] == "HALT"
    assert "below minimum" in out["reason"]


def test_banknifty_default_lot_cap():
    from trading_shared.strategies.scalping_desk.constants import (
        DEFAULT_MAX_LOTS_PER_TRADE,
        HARD_MAX_LOTS_PER_TRADE,
    )

    out = compute_utilization_lots(
        "banknifty",
        500_000,
        100,
        config={"max_trades_per_day": 3, "max_lots_per_trade": 0},
        state={"trades_today": 0, "session_start_capital": 500_000},
    )
    assert out["action"] == "TRADE"
    assert out["lots"] == DEFAULT_MAX_LOTS_PER_TRADE["banknifty"]  # one freeze chunk
    assert out["lots"] <= HARD_MAX_LOTS_PER_TRADE["banknifty"]
    assert out["lots"] <= out["exchange_freeze_lots"]


def test_utilization_halt_on_open_trade():
    out = compute_utilization_lots(
        "nifty50",
        100_000,
        120,
        config={"max_trades_per_day": 3},
        state={"active_trades": [{"status": "open"}], "trades_today": 1},
    )
    assert out["action"] == "HALT"
    assert "open trade" in out["reason"]


def test_utilization_zero_max_trades_means_unlimited():
    out = compute_utilization_lots(
        "nifty50",
        100_000,
        120,
        config={"max_trades_per_day": 0},
        state={"trades_today": 99, "session_start_capital": 100_000},
    )
    assert out["action"] == "TRADE"


def test_broker_cash_seeds_session():
    from trading_shared.strategies.scalping_desk.daily_stop import trading_day_key

    state = {"trading_day": trading_day_key()}
    config = {"capital": 50_000, "auto_capital_from_broker": True, "capital_utilization_pct": 1.0}
    state, info = ensure_session_capital(state, config, broker_cash=120_000, active_broker="angel_one")
    assert info["session_start_capital"] == 120_000
    assert info["session_capital_source"] == "broker"
    assert info["deployable_capital"] == 120_000
    assert info["session_capital_broker"] == "angel_one"


def test_broker_cash_replaces_fallback_when_flat():
    from trading_shared.strategies.scalping_desk.daily_stop import trading_day_key

    state = {
        "trading_day": trading_day_key(),
        "session_start_capital": 100_000,
        "session_capital_source": "manual",
    }
    config = {"capital": 100_000, "auto_capital_from_broker": True, "capital_utilization_pct": 1.0}
    _, info = ensure_session_capital(state, config, broker_cash=32_500.5, active_broker="angel_one")
    assert info["session_start_capital"] == 32_500.5
    assert info["session_capital_source"] == "broker"
    assert info["deployable_capital"] == 32_500.5


def test_apply_broker_capital_updates_config_for_ui_field():
    """UI capital field reads config.capital — broker sync must update it."""
    config = {"capital": 100_000, "auto_capital_from_broker": True}
    info = {"session_capital_source": "broker", "session_start_capital": 30_606.86}
    assert apply_broker_capital_to_config(config, info) is True
    assert config["capital"] == 30_606.86
    # No-op when already aligned
    assert apply_broker_capital_to_config(config, info) is False


def test_apply_broker_capital_skips_when_auto_off():
    config = {"capital": 100_000, "auto_capital_from_broker": False}
    info = {"session_capital_source": "broker", "session_start_capital": 30_606.86}
    assert apply_broker_capital_to_config(config, info) is False
    assert config["capital"] == 100_000


def test_open_trade_does_not_follow_blocked_margin():
    from trading_shared.strategies.scalping_desk.daily_stop import trading_day_key

    state = {
        "trading_day": trading_day_key(),
        "session_start_capital": 80_000,
        "session_capital_source": "broker",
        "session_capital_broker": "angel_one",
        "active_trades": [{"status": "open"}],
    }
    config = {"capital": 100_000, "auto_capital_from_broker": True, "capital_utilization_pct": 1.0}
    _, info = ensure_session_capital(state, config, broker_cash=8_000, active_broker="angel_one")
    assert info["session_start_capital"] == 80_000
    assert info["session_capital_source"] == "broker"


def test_broker_switch_reseeds_session_capital_when_flat():
    from trading_shared.strategies.scalping_desk.daily_stop import trading_day_key

    state = {
        "trading_day": trading_day_key(),
        "session_start_capital": 120_000,
        "session_capital_source": "broker",
        "session_capital_broker": "angel_one",
    }
    config = {"capital": 120_000, "auto_capital_from_broker": True, "capital_utilization_pct": 1.0}
    state, info = ensure_session_capital(
        state, config, broker_cash=45_000, active_broker="kotak_neo"
    )
    assert info["session_start_capital"] == 45_000
    assert info["session_capital_source"] == "broker"
    assert info["session_capital_broker"] == "kotak_neo"
    assert info["broker_changed"] is True
    assert state["session_capital_broker"] == "kotak_neo"


def test_broker_switch_keeps_frozen_capital_while_trade_open():
    from trading_shared.strategies.scalping_desk.daily_stop import trading_day_key

    state = {
        "trading_day": trading_day_key(),
        "session_start_capital": 120_000,
        "session_capital_source": "broker",
        "session_capital_broker": "angel_one",
        "active_trades": [{"status": "open"}],
    }
    config = {"capital": 120_000, "auto_capital_from_broker": True, "capital_utilization_pct": 1.0}
    _, info = ensure_session_capital(
        state, config, broker_cash=45_000, active_broker="kotak_neo"
    )
    assert info["session_start_capital"] == 120_000
    assert info["broker_changed"] is True
    assert info["session_capital_source"] == "broker"


def test_backtest_pnl_scales_with_lots():
    one = backtest_index_trade_pnl("CALL", 24_000, 24_010, 25, 1)
    two = backtest_index_trade_pnl("CALL", 24_000, 24_010, 25, 2)
    assert one == 250
    assert two == one * 2


def test_backtest_size_compounds_with_equity():
    from trading_shared.strategies.scalping_desk.capital_utilization import backtest_size_for_bar

    base_lots, _, _ = backtest_size_for_bar(
        initial_capital=100_000,
        instrument_key="banknifty",
        spot=55_000,
        day="2026-06-01",
        day_pnl={},
        utilization_pct=0.95,
        max_lots=0,
        current_equity=100_000,
    )
    higher_lots, deploy_high, _ = backtest_size_for_bar(
        initial_capital=100_000,
        instrument_key="banknifty",
        spot=55_000,
        day="2026-06-01",
        day_pnl={},
        utilization_pct=0.95,
        max_lots=0,
        current_equity=150_000,
    )
    lower_lots, deploy_low, _ = backtest_size_for_bar(
        initial_capital=100_000,
        instrument_key="banknifty",
        spot=55_000,
        day="2026-06-01",
        day_pnl={},
        utilization_pct=0.95,
        max_lots=0,
        current_equity=50_000,
    )
    assert base_lots >= 1
    assert higher_lots >= base_lots
    assert lower_lots <= base_lots
    assert deploy_high > deploy_low
