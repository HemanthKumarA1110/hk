"""Replay hedge selection on index bars. Missing option history uses a Black-Scholes chain."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import pandas as pd

from trading_shared.market.scrip_master import index_strike_step
from trading_shared.strategies.hedge_desk.constants import INSTRUMENTS, STRATEGY_NAMES, clamp_config
from trading_shared.strategies.hedge_desk.greeks import bs_price
from trading_shared.strategies.hedge_desk.regime import detect_regime, features_from_frame
from trading_shared.strategies.hedge_desk.service import HedgeDeskService

MAX_BARS = 900


def synthetic_chain(
    spot: float,
    *,
    step: int,
    lot_size: int,
    vol: float = 0.16,
    expiry: str = "2099-01-01",
    underlying: str = "NIFTY",
    now: datetime | None = None,
) -> dict[str, Any]:
    rows = []
    when = now or datetime.now(timezone.utc)
    expiry_text = expiry
    if expiry == "2099-01-01":
        expiry_text = (when.date() + timedelta(days=7)).isoformat()
    for offset in range(-50, 61):
        strike = round(spot / step) * step + offset * step
        if strike <= 0:
            continue
        for kind in ("CE", "PE"):
            price = bs_price(spot, strike, 7 / 365, 0.06, vol, kind)
            premium = round(max(price, 0.5), 2)
            rows.append(
                {
                    "symbol": f"SYN{int(strike)}{kind}",
                    "token": f"T{int(strike)}{kind}",
                    "strike": strike,
                    "option_type": kind,
                    "ltp": premium,
                    "bid": round(premium * 0.99, 2),
                    "ask": round(premium * 1.01, 2),
                    "iv": vol,
                    "oi": 50000,
                    "volume": 1000,
                    "expiry": expiry_text,
                    "lot_size": lot_size,
                }
            )
    return {
        "underlying": underlying,
        "spot": spot,
        "expiry": expiry_text,
        "step": step,
        "lot_size": lot_size,
        "future": {"symbol": "SYNFUT", "token": "FUT", "ltp": spot, "lot_size": lot_size, "kind": "future"},
        "rows": rows,
        "vix": round(vol * 100, 2),
    }


def run_backtest(
    df: pd.DataFrame,
    *,
    chain_at: Callable[[float], dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
    lot_size: int = 65,
    step: int = 50,
    instrument: str = "nifty50",
    underlying: str = "NIFTY",
) -> dict[str, Any]:
    cfg = clamp_config(config or {})
    cfg["auto_enabled"] = True
    fixed_lots = int((config or {}).get("backtest_lots") or 0)
    forced_strategy = (config or {}).get("backtest_strategy") or None
    if instrument not in INSTRUMENTS:
        instrument = "nifty50"
    desk = HedgeDeskService(None, 1, instrument, redis_client=None)
    desk.get_config = lambda: cfg
    desk._mode = lambda: "paper"
    if fixed_lots > 0:
        def _forced(state, config, chain, regime, manual_code, mode, manual_lots=None):
            return HedgeDeskService._try_entry(
                desk, state, config, chain, regime, manual_code, mode, manual_lots=fixed_lots,
            )

        desk._try_entry = _forced
    frame = df.reset_index(drop=True)
    if len(frame) > MAX_BARS + 60:
        frame = frame.iloc[-(MAX_BARS + 60) :].reset_index(drop=True)
    notes = []
    skipped = 0
    reasons: dict[str, int] = {}
    regimes: dict[str, int] = {}
    source = "provided_chain" if chain_at else "black_scholes_chain"
    last_chain = None
    last_time = None
    for end in range(60, len(frame)):
        window = frame.iloc[: end + 1]
        feats = features_from_frame(window)
        spot = float(window["close"].iloc[-1])
        bar_time = _bar_time(window)
        last_time = bar_time
        desk._clock = bar_time
        chain = chain_at(spot) if chain_at else synthetic_chain(
            spot, step=step, lot_size=lot_size, underlying=underlying, now=bar_time,
        )
        last_chain = chain
        result = desk.cycle(
            chain=chain,
            features=feats,
            stale=False,
            allow_entry=True,
            now=bar_time,
            manual_code=forced_strategy,
        )
        regime_name = str((result.get("regime") or {}).get("regime") or "")
        if regime_name:
            regimes[regime_name] = regimes.get(regime_name, 0) + 1
        entered = result.get("entered")
        if entered:
            notes.append(entered)
            if entered.get("ok") is False:
                skipped += 1
                reason = str(entered.get("reason") or "skipped")
                reasons[reason] = reasons.get(reason, 0) + 1
        elif result.get("blocked"):
            reason = str(result["blocked"][0])
            reasons[reason] = reasons.get(reason, 0) + 1
    state = desk.get_state("paper", now=last_time)
    if state.get("active") and last_chain is not None:
        from trading_shared.strategies.hedge_desk.chain import enrich_chain

        desk._mark_positions(state, enrich_chain(last_chain, now=last_time))
        parent = state["active"][0]
        if desk._close_parent(state, parent, cfg, "end", last_time or datetime.now(timezone.utc)):
            state["active"] = []
            desk.save_state(state)
    trades = [_trade_row(row, lot_size) for row in (state.get("history") or [])]
    open_rows = [_trade_row(row, lot_size) for row in (state.get("active") or [])]
    metrics = _metrics(trades, float(cfg.get("virtual_capital") or 0))
    regime = detect_regime(features_from_frame(frame), cfg).get("regime") if len(frame) >= 20 else "UNCERTAIN"
    return {
        "data_source": source,
        "instrument": instrument,
        "bars": max(len(frame) - 60, 0),
        "truncated": len(df) > len(frame),
        "trades": trades,
        "open": open_rows,
        "daily_pnl": state.get("daily_pnl") or 0,
        "entries": len([note for note in notes if note.get("ok")]),
        "skipped": skipped,
        "skip_reasons": reasons,
        "regimes": regimes,
        "regime": regime,
        "metrics": metrics,
        "lots": fixed_lots or None,
        "capital": float(cfg.get("virtual_capital") or 0),
    }


def prepare_hedge_backtest(db, user_id: int, instrument: str, payload: dict[str, Any]) -> dict[str, Any]:
    meta = INSTRUMENTS[instrument]
    interval = str(payload.get("interval") or "5m")
    if interval not in {"1m", "5m", "15m"}:
        raise ValueError("Interval must be 1m, 5m, or 15m")
    lots = max(int(payload.get("lots") or 1), 1)
    capital = float(payload.get("capital") or payload.get("initial_capital") or 100000)
    if capital <= 0:
        raise ValueError("Capital must be greater than zero")
    strategy = payload.get("strategy") or None
    if strategy and strategy not in STRATEGY_NAMES:
        raise ValueError("Unknown hedge strategy")
    to_date = str(payload.get("to_date") or datetime.now(timezone.utc).date().isoformat())
    from_date = str(payload.get("from_date") or (datetime.fromisoformat(to_date) - timedelta(days=5)).date().isoformat())
    from trading_shared.backtest.data_loader import BacktestDataLoader

    symbol = meta["underlying"]
    df, source = BacktestDataLoader(db).load(
        user_id=user_id,
        symbol=symbol,
        token=None,
        exchange="NSE",
        interval=interval,
        from_date=from_date,
        to_date=to_date,
        use_demo_data=bool(payload.get("use_demo_data")),
    )
    if df is None or len(df) < 80:
        raise ValueError("Not enough index candles for a hedge backtest")
    step = index_strike_step(symbol)
    lot_size = 30 if symbol == "BANKNIFTY" else 65
    cfg = clamp_config(
        {
            "virtual_capital": capital,
            "profile": payload.get("profile") or "intraday",
            "auto_enabled": True,
            "backtest_lots": lots,
        }
    )
    if strategy:
        cfg["enabled_strategies"] = {code: code == strategy for code in STRATEGY_NAMES}
        cfg["backtest_strategy"] = strategy
    cfg["backtest_lots"] = lots
    report = run_backtest(
        df,
        config=cfg,
        lot_size=lot_size,
        step=step,
        instrument=instrument,
        underlying=symbol,
    )
    report["data_source"] = f"{source}+{report['data_source']}"
    report["interval"] = interval
    report["from_date"] = from_date
    report["to_date"] = to_date
    report["strategy"] = strategy or "regime"
    return report


def _bar_time(window: pd.DataFrame) -> datetime | None:
    if "timestamp" not in window.columns and "candle_ts" not in window.columns:
        return None
    column = "timestamp" if "timestamp" in window.columns else "candle_ts"
    raw = window[column].iloc[-1]
    parsed = pd.to_datetime(raw, utc=True, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.to_pydatetime()


def _trade_row(parent: dict[str, Any], lot_size: int) -> dict[str, Any]:
    qty = 0
    for leg in parent.get("legs") or []:
        qty = int(leg.get("qty") or 0)
        break
    lots = int(qty / lot_size) if lot_size and qty else None
    return {
        "strategy": parent.get("strategy"),
        "name": parent.get("name"),
        "pnl": parent.get("combined_pnl"),
        "exit_reason": parent.get("exit_reason") or ("open" if parent.get("status") == "open" else ""),
        "opened_at": parent.get("opened_at"),
        "closed_at": parent.get("closed_at"),
        "max_loss": parent.get("max_loss"),
        "max_profit": parent.get("max_profit"),
        "stop_pnl": parent.get("stop_pnl"),
        "target_pnl": parent.get("target_pnl"),
        "lots": lots,
    }


def _metrics(trades: list[dict[str, Any]], capital: float) -> dict[str, Any]:
    pnls = [float(row.get("pnl") or 0) for row in trades]
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl < 0]
    equity = capital
    peak = capital
    max_dd = 0.0
    curve = [round(capital, 2)]
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        curve.append(round(equity, 2))
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    return {
        "trades": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(pnls), 4) if pnls else 0.0,
        "total_pnl": round(sum(pnls), 2),
        "avg_pnl": round(sum(pnls) / len(pnls), 2) if pnls else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "max_drawdown": round(max_dd, 2),
        "final_capital": round(equity, 2),
        "equity_curve": curve,
    }
