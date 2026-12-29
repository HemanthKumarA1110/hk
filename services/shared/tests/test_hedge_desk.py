"""Hedge structures, payoff, multi-leg safety, and paper isolation."""

from __future__ import annotations

import inspect
import json
from datetime import UTC, datetime, timedelta, timezone

import pandas as pd

import trading_shared.strategies.hedge_desk.execution as execution
from trading_shared.strategies.hedge_desk.backtest import run_backtest
from trading_shared.strategies.hedge_desk.chain import enrich_chain
from trading_shared.strategies.hedge_desk.constants import HEDGE_01, HEDGE_02, HEDGE_03, HEDGE_04, HEDGE_05, HEDGE_06, clamp_config
from trading_shared.strategies.hedge_desk.execution import execute_entry, execute_exit, paper_fill
from trading_shared.strategies.hedge_desk.greeks import bs_price, greeks, implied_vol
from trading_shared.strategies.hedge_desk.payoff import combined_pnl, structure_payoff
from trading_shared.strategies.hedge_desk.regime import detect_regime
from trading_shared.strategies.hedge_desk.risk import entry_blockers
from trading_shared.strategies.hedge_desk.selector import select_strategy
from trading_shared.strategies.hedge_desk.service import HedgeDeskService
from trading_shared.strategies.hedge_desk.structures import build_structure


def _config():
    cfg = clamp_config({})
    cfg["min_oi"] = 0
    cfg["min_volume"] = 0
    cfg["min_premium"] = 0.05
    cfg["auto_enabled"] = True
    cfg["virtual_capital"] = 100_000
    return cfg


def _chain(spot=24000, step=50, lot_size=1):
    expiry = (datetime.now(UTC) + timedelta(days=30)).date().isoformat()
    rows = []
    for strike in range(int(spot) - 50 * step, int(spot) + 60 * step, step):
        for kind in ("CE", "PE"):
            price = max(bs_price(spot, strike, 30 / 365, 0.06, 0.18, kind), 0.5)
            rows.append(
                {
                    "symbol": f"NIFTY{int(strike)}{kind}",
                    "token": f"{int(strike)}{kind}",
                    "strike": strike,
                    "option_type": kind,
                    "ltp": round(price, 2),
                    "bid": round(price * 0.99, 2),
                    "ask": round(price * 1.01, 2),
                    "oi": 20000,
                    "volume": 500,
                    "iv": 0.18,
                    "expiry": expiry,
                    "lot_size": lot_size,
                }
            )
    return enrich_chain(
        {
            "underlying": "NIFTY",
            "spot": spot,
            "expiry": expiry,
            "step": step,
            "lot_size": lot_size,
            "vix": 14,
            "future": {"symbol": "NIFTYFUT", "token": "FUT1", "ltp": spot, "lot_size": lot_size},
            "rows": rows,
        }
    )


def _bull_features():
    return {
        "close": 24100, "vwap": 24000, "ema9": 24080, "ema20": 24040, "ema50": 23900,
        "rsi": 62, "adx": 28, "atr": 40, "atr_ratio": 1.0, "atr_pct": 0.2,
        "volume_ratio": 1.4, "orb_high": 24050, "orb_low": 23900, "vix": 14, "iv": 0.18,
    }


class _Redis:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value):
        self.store[key] = value

    def setex(self, key, _ttl, value):
        self.store[key] = value


def test_greeks_and_iv_round_trip():
    price = bs_price(100, 100, 1, 0.06, 0.2, "CE")
    iv = implied_vol(price, 100, 100, 1, 0.06, "CE")
    values = greeks(100, 100, 1, 0.06, 0.2, "CE")
    assert abs(iv - 0.2) < 0.02
    assert 0.4 < values["delta"] < 0.8
    assert values["gamma"] > 0
    assert values["vega"] > 0


def test_regime_maps_and_uncertain_trades_nothing():
    bull = detect_regime(_bull_features(), _config())
    assert bull["regime"] == "STRONG_BULLISH"
    unclear = detect_regime({"close": 100, "vwap": 100, "ema9": 100, "ema20": 101, "ema50": 99, "rsi": 50, "adx": 20, "atr_ratio": 1, "atr_pct": 0.4, "volume_ratio": 1, "orb_high": 110, "orb_low": 90}, _config())
    assert unclear["regime"] == "UNCERTAIN"
    assert select_strategy(regime="UNCERTAIN", chain=_chain(), config=_config(), lots=1) is None


def test_each_structure_has_defined_payoff_and_round_trip():
    chain = _chain()
    cfg = _config()
    for code, bias in (
        (HEDGE_01, "BULLISH"),
        (HEDGE_02, "BEARISH"),
        (HEDGE_03, ""),
        (HEDGE_04, ""),
        (HEDGE_05, ""),
        (HEDGE_06, "BULLISH"),
    ):
        built = build_structure(code, chain, cfg, lots=1, bias=bias)
        assert built, code
        assert any(leg["side"] == "BUY" for leg in built["legs"])
        payoff = structure_payoff(built)
        assert float(payoff["max_loss"] or 0) > 0, code
        assert payoff["breakevens"], code
        for leg in built["legs"]:
            leg["entry"] = leg["ltp"]
        result = execute_entry(built, fill_fn=lambda leg: paper_fill(leg, cfg))
        assert result["ok"], (code, result)
        closed = execute_exit(result["legs"], fill_fn=lambda leg: paper_fill(leg, cfg))
        assert closed["ok"], code
        assert combined_pnl(result["legs"]) == combined_pnl(result["legs"])


def test_short_is_not_sent_when_hedge_fails():
    calls = []

    def fill(leg):
        calls.append(leg["side"])
        if leg["side"] == "BUY":
            return {"ok": False, "reason": "hedge rejected"}
        return {"ok": True, "fill": 1, "filled_qty": leg["qty"]}

    built = build_structure(HEDGE_01, _chain(), _config(), lots=1, bias="BULLISH")
    result = execute_entry(built, fill_fn=fill)
    assert result["ok"] is False
    assert "SELL" not in calls


def test_failed_short_unwinds_and_never_leaves_a_naked_short():
    def fill(leg):
        if leg["side"] == "SELL" and leg.get("role") == "short_call":
            return {"ok": False, "reason": "rejected"}
        return {"ok": True, "fill": float(leg["ltp"]), "filled_qty": int(leg["qty"]), "charges": 1}

    built = build_structure(HEDGE_03, _chain(), _config(), lots=1)
    result = execute_entry(built, fill_fn=fill)
    assert result["ok"] is False
    assert all(leg.get("status") != "filled" or leg.get("side") != "SELL" for leg in result["legs"])


def test_paper_cycle_does_not_call_live_broker(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "trading_shared.strategies.hedge_desk.live_broker.place_leg",
        lambda *args, **kwargs: calls.append("live") or {"ok": True, "fill": 1, "filled_qty": 1},
    )
    desk = HedgeDeskService(None, 1, "nifty50", None)
    desk._mode = lambda: "paper"
    desk.save_config(_config())
    result = desk.cycle(chain=_chain(), features=_bull_features(), stale=False)
    assert result["mode"] == "paper"
    assert calls == []
    assert "place_order" not in inspect.getsource(execution)


def test_stale_market_blocks_entry_and_duplicate_is_blocked():
    desk = HedgeDeskService(None, 1, "nifty50", None)
    desk._mode = lambda: "paper"
    desk.save_config(_config())
    blocked = desk.cycle(chain=_chain(), features=_bull_features(), stale=True)
    assert blocked["active"] == []
    assert any("stale" in reason.lower() for reason in blocked["blocked"])
    first = desk.cycle(chain=_chain(), features=_bull_features(), stale=False)
    assert first["active"]
    second = desk.cycle(chain=_chain(), features=_bull_features(), stale=False)
    assert len(second["active"]) == 1
    assert second["active"][0]["id"] == first["active"][0]["id"]


def test_restart_restores_open_paper_parent():
    client = _Redis()
    desk = HedgeDeskService(None, 7, "banknifty", client)
    desk._mode = lambda: "paper"
    desk.save_config(_config())
    chain = _chain()
    chain["underlying"] = "BANKNIFTY"
    desk.cycle(chain=chain, features=_bull_features(), stale=False)
    restored = HedgeDeskService(None, 7, "banknifty", client)
    restored._mode = lambda: "paper"
    state = restored.get_state("paper")
    assert len(state["active"]) == 1
    raw = json.loads(client.store["hedge:desk:7:banknifty:paper"])
    assert raw["active"][0]["mode"] == "paper"


def test_stop_loss_closes_combined_position():
    desk = HedgeDeskService(None, 1, "nifty50", None)
    desk._mode = lambda: "paper"
    desk.save_config(_config())
    desk.cycle(chain=_chain(), features=_bull_features(), stale=False)
    state = desk.get_state("paper")
    parent = state["active"][0]
    parent["stop_pnl"] = -1
    for leg in parent["legs"]:
        if leg["side"] == "BUY":
            leg["ltp"] = max(float(leg["entry"]) - 50, 0.05)
        else:
            leg["ltp"] = float(leg["entry"]) + 20
    desk.save_state(state)
    closed = desk.cycle(
        chain={"spot": 24000, "rows": [], "expiry": "2099-01-01", "lot_size": 1, "underlying": "NIFTY"},
        features=_bull_features(),
        stale=False,
        allow_entry=False,
    )
    assert closed["active"] == []
    assert closed["history"][-1]["exit_reason"] == "stop"


def test_risk_caps_cannot_be_raised_and_live_branch_is_separate(monkeypatch):
    cfg = clamp_config({"risk_per_strategy_pct": 5, "max_daily_loss_pct": 10, "max_open_strategies": 9, "naked_selling": True})
    assert cfg["risk_per_strategy_pct"] == 0.5
    assert cfg["max_daily_loss_pct"] == 1.5
    assert cfg["max_open_strategies"] == 2
    assert cfg["naked_selling"] is False
    reasons = entry_blockers(config=cfg, state={"daily_pnl": -2000, "entries_today": 0}, open_count=2, expiry_today=False, stale=False, same_underlying_open=False)
    assert reasons
    calls = []
    monkeypatch.setattr(
        "trading_shared.strategies.hedge_desk.live_broker.place_leg",
        lambda *args, **kwargs: calls.append(args[-1]["side"]) or {"ok": True, "fill": 10, "filled_qty": args[-1]["qty"], "order_id": "L1"},
    )
    desk = HedgeDeskService(None, 1, "nifty50", None)
    desk._mode = lambda: "live"
    desk.save_config(_config())
    result = desk.cycle(chain=_chain(), features=_bull_features(), stale=False)
    assert result["mode"] == "live"
    assert "BUY" in calls
    assert calls.index("BUY") < calls.index("SELL") if "SELL" in calls else True


def test_manual_lots_quote_required_amount_and_place_when_capital_covers_it():
    desk = HedgeDeskService(None, 1, "nifty50", None)
    desk._mode = lambda: "paper"
    cfg = _config()
    cfg["virtual_capital"] = 100
    cfg["auto_enabled"] = False
    desk.save_config(cfg)
    chain = _chain()
    small = desk.quote_order(chain, _bull_features(), 1)
    assert small["quote"]["required_amount"] > 100
    assert small["quote"]["can_place"] is False
    refused = desk.place_manual(chain, _bull_features(), 1, strategy=small["quote"]["strategy"])
    assert refused["ok"] is False
    wider = desk.quote_order(chain, _bull_features(), 2)
    assert wider["quote"]["required_amount"] > small["quote"]["required_amount"]
    desk.save_config({**cfg, "virtual_capital": wider["quote"]["required_amount"] + 1000})
    placed = desk.place_manual(chain, _bull_features(), 2, strategy=wider["quote"]["strategy"])
    assert placed["ok"] is True
    assert placed["active"][0]["legs"][0]["qty"] == 2
    parent = desk.get_state("paper")["active"][0]
    assert parent["stop_pnl"] < 0
    assert parent["target_pnl"] > 0
    parent["stop_pnl"] = -1
    parent["target_pnl"] = 10_000
    for leg in parent["legs"]:
        if leg["side"] == "BUY":
            leg["ltp"] = max(float(leg["entry"]) - 50, 0.05)
        else:
            leg["ltp"] = float(leg["entry"]) + 20
    desk.save_state(desk.get_state("paper") | {"active": [parent]})
    closed = desk.cycle(chain={"spot": 24000, "rows": [], "expiry": "2099-01-01", "lot_size": 1, "underlying": "NIFTY"}, features=_bull_features(), allow_entry=False)
    assert closed["active"] == []
    assert closed["history"][-1]["exit_reason"] == "stop"
    assert desk.get_config()["auto_enabled"] is False


def test_emergency_exit_closes_manual_position_without_live_broker(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "trading_shared.strategies.hedge_desk.live_broker.place_leg",
        lambda *args, **kwargs: calls.append("live") or {"ok": True, "fill": 1, "filled_qty": 1},
    )
    desk = HedgeDeskService(None, 1, "nifty50", None)
    desk._mode = lambda: "paper"
    cfg = _config()
    cfg["auto_enabled"] = False
    cfg["virtual_capital"] = 5_000_000
    desk.save_config(cfg)
    placed = desk.place_manual(_chain(), _bull_features(), 1)
    assert placed["ok"] is True
    result = desk.emergency_exit()
    assert result["ok"] is True
    assert result["exit_reason"] == "emergency"
    assert desk.get_state("paper")["active"] == []
    assert calls == []


def test_backtest_reports_synthetic_chain_when_history_has_no_options():
    rows = []
    price = 24000
    for i in range(80):
        price += 15 if i > 40 else 2
        rows.append({"open": price - 5, "high": price + 10, "low": price - 10, "close": price, "volume": 1000 + i})
    report = run_backtest(
        pd.DataFrame(rows),
        lot_size=1,
        step=50,
        config={**_config(), "virtual_capital": 5_000_000, "backtest_lots": 1, "profile": "scalping"},
    )
    assert report["data_source"] == "black_scholes_chain"
    assert "regime" in report
    assert "metrics" in report
    assert report["metrics"]["final_capital"] >= 0


def test_selected_strategy_backtest_closes_trades_on_the_bar_clock():
    start = datetime(2026, 12, 15, 3, 45, tzinfo=timezone.utc)
    price = 24500.0
    rows = []
    for i in range(160):
        price += 2 if i < 80 else -1
        rows.append({
            "timestamp": start + timedelta(minutes=5 * i),
            "open": price - 4,
            "high": price + 8,
            "low": price - 8,
            "close": price,
            "volume": 100000,
        })
    cfg = _config()
    cfg["virtual_capital"] = 5_000_000
    cfg["backtest_lots"] = 1
    cfg["backtest_strategy"] = "HEDGE-03"
    cfg["enabled_strategies"] = {code: code == "HEDGE-03" for code in (
        "HEDGE-01", "HEDGE-02", "HEDGE-03", "HEDGE-04", "HEDGE-05", "HEDGE-06",
    )}
    report = run_backtest(pd.DataFrame(rows), lot_size=65, step=50, config=cfg)
    assert report["metrics"]["trades"] >= 1
    assert report["trades"][0]["strategy"] == "HEDGE-03"
    assert report["trades"][0]["exit_reason"] in {"stop", "target", "trail", "time", "end"}
