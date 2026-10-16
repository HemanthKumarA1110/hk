"""Bar-by-bar intraday backtest engine with transaction costs and risk-based sizing."""

from __future__ import annotations

import pandas as pd

from trading_shared.backtest.types import BacktestTrade
from trading_shared.strategies.intraday_desk.catalog import catalog_entry
from trading_shared.strategies.intraday_desk.session import (
    COST_MODEL_LABEL,
    enrich_for_strategy,
    enrich_intraday_frame,
    is_force_exit_bar,
    position_qty,
    trading_date,
    transaction_cost,
)
from trading_shared.strategies.intraday_desk.strategies import get_strategy

WARMUP = 25


def _unpack_exit(exit_result) -> tuple[float, str, float] | None:
    """Normalize try_exit to (price, reason, qty_fraction)."""
    if not exit_result:
        return None
    if len(exit_result) == 3:
        price, reason, frac = exit_result
        return float(price), str(reason), float(frac)
    price, reason = exit_result
    return float(price), str(reason), 1.0


def run_intraday_strategy_backtest(
    df: pd.DataFrame,
    strategy_code: str,
    symbol: str,
    *,
    initial_capital: float = 100_000.0,
    risk_pct: float = 1.0,
    ai_entry: bool = False,
    ai_exit: bool = False,
    params: dict | None = None,
) -> dict:
    entry_meta = catalog_entry(strategy_code)
    if not entry_meta:
        raise ValueError(f"Unknown intraday strategy code: {strategy_code}")

    if len(df) < WARMUP + 5:
        raise ValueError(f"Insufficient bars ({len(df)}). Need at least {WARMUP + 5}.")

    from trading_shared.strategies.intraday_desk.intra_orb_tuning import (
        merge_intra_orb_params,
        minutes_to_time,
    )
    from trading_shared.strategies.intraday_desk.strategies.orb import OpeningRangeBreakout
    from trading_shared.strategies.intraday_desk.strategies.orb_vwap_adx import OrbVwapAdxFilter
    from trading_shared.strategies.intraday_desk.strategies.vwap_orb_trend import VwapOrbTrendFilter

    force_exit = None
    if strategy_code == "INTRA-ORB":
        orb_params = merge_intra_orb_params(params)
        prepared = enrich_intraday_frame(
            df,
            or_end=minutes_to_time(int(orb_params["or_end_min"])),
            ema_periods=[9, 21, int(orb_params["ema_period"])],
            vol_lookback=int(orb_params["vol_lookback"]),
            ema_trend_period=int(orb_params["ema_period"]),
            atr_period=int(orb_params.get("atr_period") or 14),
        )
        strategy = OpeningRangeBreakout(orb_params)
        force_exit = minutes_to_time(int(orb_params["force_exit_min"]))
        if params and "risk_pct" in params:
            risk_pct = float(params["risk_pct"])
        elif orb_params.get("risk_pct") is not None:
            risk_pct = float(orb_params["risk_pct"])
    elif strategy_code == "INTRA-VWAP-ORB":
        strategy = VwapOrbTrendFilter(params)
        trail_p = int(getattr(strategy, "trail_ema_period", strategy.ema_fast) or strategy.ema_fast)
        ema_periods = sorted({strategy.ema_fast, strategy.ema_slow, trail_p, 5, 8, 13})
        prepared = enrich_intraday_frame(
            df,
            or_end=strategy.or_end,
            ema_periods=ema_periods,
            vol_lookback=strategy.vol_lookback,
            ema_trend_period=strategy.ema_slow,
            atr_period=strategy.atr_period,
        )
        force_exit = strategy.force_exit
        if params and "risk_pct" in params:
            risk_pct = float(params["risk_pct"])
        elif getattr(strategy, "risk_pct", None) is not None:
            risk_pct = float(strategy.risk_pct)
    elif strategy_code == "INTRA-ORB-VWAP-ADX":
        strategy = OrbVwapAdxFilter(params)
        ema_periods = sorted({strategy.ema_fast, strategy.ema_slow, 20, 50})
        prepared = enrich_intraday_frame(
            df,
            or_end=strategy.or_end,
            ema_periods=ema_periods,
            vol_lookback=strategy.vol_lookback,
            ema_trend_period=strategy.ema_slow,
            atr_period=strategy.atr_period,
            adx_period=int(strategy.params.get("adx_period") or 14),
        )
        force_exit = strategy.force_exit
        if params and "risk_pct" in params:
            risk_pct = float(params["risk_pct"])
        elif getattr(strategy, "risk_pct", None) is not None:
            risk_pct = float(strategy.risk_pct)
    else:
        prepared = enrich_for_strategy(df, strategy_code)
        strategy = get_strategy(strategy_code=strategy_code, params=params)

    max_trades_per_day = int(getattr(strategy, "max_trades_per_day", 1) or 1)

    capital = initial_capital
    equity_curve: list[float] = []
    trades: list[BacktestTrade] = []
    trade_extras: list[dict] = []
    position = None
    daily_trade_count: dict = {}

    for i in range(WARMUP, len(prepared)):
        row = prepared.iloc[i]
        ts = row["timestamp"]
        day = trading_date(ts)

        if position is not None:
            exit_result = strategy.try_exit(position, prepared, i)
            exit_price = None
            exit_reason = ""
            qty_frac = 1.0

            if is_force_exit_bar(ts, force_exit_time=force_exit):
                exit_price = float(row["close"])
                exit_reason = "eod"
                qty_frac = 1.0
            else:
                unpacked = _unpack_exit(exit_result)
                if unpacked:
                    exit_price, exit_reason, qty_frac = unpacked

            if ai_exit and exit_price is None:
                from trading_shared.ai.trade_reasoning import evaluate_dynamic_exit

                segment = prepared.iloc[max(0, i - 29) : i + 1]
                dynamic = evaluate_dynamic_exit(
                    engine="intraday",
                    side=position["side"],
                    entry=float(position["entry_price"]),
                    stop=float(position["stoploss"]),
                    target=float(position["target"]) if position.get("target") else None,
                    strategy=strategy_code,
                    current=float(row["close"]),
                    candles=segment,
                    vwap=float(row.get("vwap") or row["close"]),
                    bar_time=ts,
                )
                if dynamic.get("should_exit") and dynamic.get("confidence_score", 0) >= 95:
                    exit_price = float(row["close"])
                    exit_reason = "ai_dynamic_exit"
                    qty_frac = 1.0

            if exit_price is not None:
                close_qty = int(position["qty"])
                if 0 < qty_frac < 1:
                    close_qty = max(1, int(round(position["qty"] * qty_frac)))
                    if close_qty >= int(position["qty"]):
                        close_qty = int(position["qty"])
                        qty_frac = 1.0

                gross = (
                    (exit_price - position["entry_price"]) * close_qty
                    if position["side"] == "BUY"
                    else (position["entry_price"] - exit_price) * close_qty
                )
                costs = transaction_cost(position["entry_price"], exit_price, close_qty)
                pnl = round(gross - costs, 2)
                notional = position["entry_price"] * close_qty
                entry_px = float(position["entry_price"])
                init_stop = float(position.get("initial_stoploss") or position["stoploss"])
                risk_per_unit = abs(entry_px - init_stop)
                r_multiple = (
                    round((pnl + costs) / (risk_per_unit * close_qty), 4)
                    if risk_per_unit > 0 and close_qty > 0
                    else 0.0
                )
                trades.append(
                    BacktestTrade(
                        entry_ts=position["entry_ts"],
                        exit_ts=str(ts),
                        side=position["side"],
                        symbol=symbol,
                        entry_price=position["entry_price"],
                        exit_price=round(exit_price, 2),
                        qty=close_qty,
                        pnl=pnl,
                        return_pct=round(pnl / notional * 100, 2) if notional else 0.0,
                        stoploss=position["stoploss"],
                        target=position["target"],
                        exit_reason=exit_reason,
                    )
                )
                # Attach extended fields on the dict after to_dict via side channel list.
                trade_extras.append(
                    {
                        "gross_pnl": round(gross, 2),
                        "costs": round(costs, 2),
                        "r_multiple": r_multiple,
                        "initial_stoploss": init_stop,
                        "context": position.get("context"),
                    }
                )
                capital += pnl

                # Partial scale-out: keep remainder and mark scaled_out.
                if qty_frac < 1 and close_qty < int(position["qty"]):
                    position["qty"] = int(position["qty"]) - close_qty
                    position["scaled_out"] = True
                else:
                    on_closed = getattr(strategy, "on_trade_closed", None)
                    if callable(on_closed):
                        try:
                            on_closed(day=day, exit_reason=exit_reason, r_multiple=r_multiple, ts=ts)
                        except TypeError:
                            on_closed(day=day, exit_reason=exit_reason)
                    position = None
        else:
            at_daily_cap = max_trades_per_day > 0 and daily_trade_count.get(day, 0) >= max_trades_per_day
            signal = strategy.try_entry(prepared, i, at_daily_cap)
            if signal and not is_force_exit_bar(ts, force_exit_time=force_exit):
                if ai_entry:
                    from trading_shared.ai.trade_reasoning import evaluate_entry_confirmation

                    segment = prepared.iloc[max(0, i - 19) : i + 1]
                    confirmation = evaluate_entry_confirmation(
                        strategy=strategy_code,
                        side=signal.side,
                        entry=float(signal.entry),
                        stop=float(signal.stoploss),
                        target=float(signal.target) if signal.target else None,
                        candles=segment,
                        timeframe="5m",
                        rsi=float(row.get("rsi14") or 50),
                        atr=float(row.get("atr") or 0) or None,
                        vwap=float(row.get("vwap") or signal.entry),
                        volume_ratio=float(row.get("volume_ratio") or 1),
                    )
                    if confirmation.get("confidence_score", 100) < 20:
                        equity_curve.append(round(capital, 2))
                        continue
                qty = position_qty(capital, signal.entry, signal.stoploss, risk_pct)
                if qty > 0:
                    position = {
                        "entry_ts": str(ts),
                        "side": signal.side,
                        "entry_price": round(signal.entry, 2),
                        "qty": qty,
                        "stoploss": signal.stoploss,
                        "initial_stoploss": signal.stoploss,
                        "target": signal.target,
                        "trailing_pct": signal.trailing_pct,
                        "strategy_code": strategy_code,
                        "highest_price": round(signal.entry, 2),
                        "lowest_price": round(signal.entry, 2),
                        "scaled_out": False,
                        "breakeven_moved": False,
                        "context": getattr(signal, "context", None),
                        "risk_amount": round(abs(signal.entry - signal.stoploss) * qty, 2),
                    }
                    daily_trade_count[day] = daily_trade_count.get(day, 0) + 1
                elif getattr(strategy, "last_reject_reason", None) is None:
                    # Sizing failure after a valid signal.
                    reject = getattr(strategy, "_reject", None)
                    if callable(reject):
                        from trading_shared.strategies.intraday_desk import reject_codes as RC

                        reject(RC.SIZING_ZERO, entry=signal.entry, stop=signal.stoploss)

        equity_curve.append(round(capital, 2))

    return _build_result(
        initial_capital,
        capital,
        equity_curve,
        trades,
        strategy_code,
        entry_meta["label"],
        ai_entry,
        ai_exit,
        trade_extras=trade_extras,
        reject_log=list(getattr(strategy, "reject_log", []) or []),
    )


def _build_result(
    initial_capital: float,
    capital: float,
    equity_curve: list[float],
    trades: list[BacktestTrade],
    strategy_code: str,
    strategy_label: str,
    ai_entry: bool = False,
    ai_exit: bool = False,
    trade_extras: list[dict] | None = None,
    reject_log: list[dict] | None = None,
) -> dict:
    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    gross_profit = sum(t.pnl for t in wins)
    gross_loss = abs(sum(t.pnl for t in losses))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else round(gross_profit, 2)

    peak = equity_curve[0] if equity_curve else capital
    max_dd = 0.0
    for value in equity_curve:
        if value > peak:
            peak = value
        if peak > 0:
            max_dd = max(max_dd, (peak - value) / peak * 100)

    total_pnl = round(capital - initial_capital, 2)
    trade_dicts = [t.to_dict() for t in trades]
    extras = trade_extras or []
    r_vals: list[float] = []
    gross_sum = 0.0
    cost_sum = 0.0
    for i, td in enumerate(trade_dicts):
        if i < len(extras):
            td.update({k: v for k, v in extras[i].items() if k != "context" or v is not None})
            r_vals.append(float(extras[i].get("r_multiple") or 0))
            gross_sum += float(extras[i].get("gross_pnl") or 0)
            cost_sum += float(extras[i].get("costs") or 0)

    # Consecutive W/L
    max_cw = max_cl = cw = cl = 0
    for t in trades:
        if t.pnl > 0:
            cw += 1
            cl = 0
            max_cw = max(max_cw, cw)
        else:
            cl += 1
            cw = 0
            max_cl = max(max_cl, cl)

    long_n = sum(1 for t in trades if t.side == "BUY")
    short_n = sum(1 for t in trades if t.side == "SELL")
    largest_win = max((t.pnl for t in wins), default=0.0)
    largest_loss = min((t.pnl for t in losses), default=0.0)

    # Trades per month (approx from entry timestamps)
    months: set[str] = set()
    for t in trades:
        try:
            ts = pd.to_datetime(t.entry_ts, errors="coerce")
            if ts is not None and not pd.isna(ts):
                months.add(f"{ts.year}-{ts.month:02d}")
        except Exception:
            pass
    trades_per_month = round(len(trades) / max(len(months), 1), 2) if trades else 0.0

    import statistics

    avg_r = round(sum(r_vals) / len(r_vals), 4) if r_vals else 0.0
    median_r = round(statistics.median(r_vals), 4) if r_vals else 0.0

    # Simple CAGR if we have equity span
    cagr = None
    if len(equity_curve) > 1 and initial_capital > 0 and capital > 0:
        # Approximate trading days from bar count / ~75 bars/day
        approx_days = max(len(equity_curve) / 75.0, 1.0)
        years = approx_days / 252.0
        if years > 0:
            cagr = round(((capital / initial_capital) ** (1 / years) - 1) * 100, 2)

    return {
        "initial_capital": initial_capital,
        "final_capital": round(capital, 2),
        "equity_curve": equity_curve,
        "trades": trade_dicts,
        "total_trades": len(trades),
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "win_rate": round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
        "max_drawdown": round(max_dd, 2),
        "profit_factor": profit_factor,
        "total_pnl": total_pnl,
        "gross_pnl": round(gross_sum, 2),
        "total_costs": round(cost_sum, 2),
        "avg_trade_pnl": round(total_pnl / len(trades), 2) if trades else 0.0,
        "avg_winner": round(sum(t.pnl for t in wins) / len(wins), 2) if wins else 0.0,
        "avg_loser": round(sum(t.pnl for t in losses) / len(losses), 2) if losses else 0.0,
        "expectancy": round(total_pnl / len(trades), 2) if trades else 0.0,
        "avg_r": avg_r,
        "median_r": median_r,
        "largest_winner": round(largest_win, 2),
        "largest_loser": round(largest_loss, 2),
        "max_consec_wins": max_cw,
        "max_consec_losses": max_cl,
        "long_trades": long_n,
        "short_trades": short_n,
        "trades_per_month": trades_per_month,
        "cagr_pct": cagr,
        "strategy_code": strategy_code,
        "strategy_label": strategy_label,
        "cost_model": COST_MODEL_LABEL,
        "ai_entry": ai_entry,
        "ai_exit": ai_exit,
        "reject_log_sample": (reject_log or [])[-50:],
        "reject_counts": _count_rejects(reject_log or []),
    }


def _count_rejects(reject_log: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in reject_log:
        reason = str(row.get("reason") or "unknown")
        counts[reason] = counts.get(reason, 0) + 1
    return counts


def _merge_equity_curve(initial_capital: float, trade_lists: list[list[dict]]) -> list[float]:
    events: list[tuple[str, float]] = []
    for trades in trade_lists:
        for trade in trades:
            events.append((str(trade["exit_ts"]), float(trade["pnl"])))
    events.sort(key=lambda item: item[0])
    equity = initial_capital
    curve = [round(equity, 2)]
    for _, pnl in events:
        equity += pnl
        curve.append(round(equity, 2))
    return curve


def run_intraday_universe_backtest(
    loader,
    *,
    user_id: int,
    strategy_code: str,
    exchange: str,
    interval: str,
    from_date: str,
    to_date: str,
    use_demo_data: bool,
    initial_capital: float,
    risk_pct: float,
    top_n: int = 10,
    universe: list[str] | None = None,
    ai_entry: bool = False,
    ai_exit: bool = False,
    params: dict | None = None,
    symbol_frames: list[tuple[str, pd.DataFrame]] | None = None,
    picks: list[dict] | None = None,
) -> dict:
    """Screen Nifty 50 history, pick top names, and backtest each with split capital."""
    from trading_shared.strategies.intraday_desk.stock_picker import default_universe, rank_universe

    entry_meta = catalog_entry(strategy_code)
    if not entry_meta:
        raise ValueError(f"Unknown intraday strategy code: {strategy_code}")

    data_source = "cache"
    if symbol_frames is None:
        symbols = universe or default_universe()
        symbol_frames = []
        data_source = "demo"

        for symbol in symbols:
            try:
                token, resolved = loader.resolve_token(symbol, None)
                df, source = loader.load(
                    user_id=user_id,
                    symbol=resolved,
                    token=token,
                    exchange=exchange,
                    interval=interval,
                    from_date=from_date,
                    to_date=to_date,
                    use_demo_data=use_demo_data,
                )
                if len(df) >= WARMUP + 5:
                    symbol_frames.append((resolved, df))
                    data_source = source
            except Exception:
                continue

    if not symbol_frames:
        raise ValueError("No symbols with sufficient historical data for screening.")

    if picks is None:
        ranked = rank_universe(symbol_frames, strategy_code)
        if not ranked:
            raise ValueError("Could not rank any symbols for the selected strategy.")
        picks = ranked[: max(1, min(top_n, len(ranked)))]
    pick_symbols = {row["symbol"] for row in picks}
    frame_map = {sym: df for sym, df in symbol_frames if sym in pick_symbols}

    capital_each = initial_capital / len(picks)
    stock_results: list[dict] = []
    all_trades: list[dict] = []

    for pick in picks:
        symbol = pick["symbol"]
        df = frame_map.get(symbol)
        if df is None:
            continue
        try:
            result = run_intraday_strategy_backtest(
                df=df,
                strategy_code=strategy_code,
                symbol=symbol,
                initial_capital=capital_each,
                risk_pct=risk_pct,
                ai_entry=ai_entry,
                ai_exit=ai_exit,
                params=params,
            )
        except ValueError:
            continue
        stock_results.append(
            {
                "symbol": symbol,
                "score": pick.get("score"),
                "screen_score": pick.get("screen_score"),
                "preview_win_rate": pick.get("preview_win_rate"),
                "total_trades": result["total_trades"],
                "win_rate": result["win_rate"],
                "total_pnl": result["total_pnl"],
                "profit_factor": result["profit_factor"],
            }
        )
        all_trades.extend(result["trades"])

    if not stock_results:
        raise ValueError("Backtest produced no results for picked symbols.")

    stock_results.sort(key=lambda row: row["total_pnl"], reverse=True)
    total_pnl = round(sum(row["total_pnl"] for row in stock_results), 2)
    final_capital = round(initial_capital + total_pnl, 2)
    total_trades = sum(row["total_trades"] for row in stock_results)
    wins = [t for t in all_trades if t["pnl"] > 0]
    losses = [t for t in all_trades if t["pnl"] <= 0]
    gross_profit = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else round(gross_profit, 2)
    equity_curve = _merge_equity_curve(initial_capital, [all_trades])

    peak = equity_curve[0]
    max_dd = 0.0
    for value in equity_curve:
        if value > peak:
            peak = value
        if peak > 0:
            max_dd = max(max_dd, (peak - value) / peak * 100)

    all_trades.sort(key=lambda t: str(t["exit_ts"]))

    base = _build_result(
        initial_capital,
        final_capital,
        equity_curve,
        [],
        strategy_code,
        entry_meta["label"],
        ai_entry,
        ai_exit,
    )
    gross_pnl = round(sum(float(t.get("gross_pnl") or t.get("pnl") or 0) for t in all_trades), 2)
    total_costs = round(sum(float(t.get("costs") or 0) for t in all_trades), 2)
    r_vals = [float(t["r_multiple"]) for t in all_trades if t.get("r_multiple") is not None]
    import statistics

    max_cw = max_cl = cw = cl = 0
    for t in all_trades:
        if float(t.get("pnl") or 0) > 0:
            cw += 1
            cl = 0
            max_cw = max(max_cw, cw)
        else:
            cl += 1
            cw = 0
            max_cl = max(max_cl, cl)

    base.update(
        {
            "trades": all_trades,
            "total_trades": total_trades,
            "winning_trades": len(wins),
            "losing_trades": len(losses),
            "win_rate": round(len(wins) / total_trades * 100, 2) if total_trades else 0.0,
            "profit_factor": profit_factor,
            "total_pnl": total_pnl,
            "gross_pnl": gross_pnl,
            "total_costs": total_costs,
            "avg_trade_pnl": round(total_pnl / total_trades, 2) if total_trades else 0.0,
            "avg_winner": round(sum(t["pnl"] for t in wins) / len(wins), 2) if wins else 0.0,
            "avg_loser": round(sum(t["pnl"] for t in losses) / len(losses), 2) if losses else 0.0,
            "expectancy": round(total_pnl / total_trades, 2) if total_trades else 0.0,
            "avg_r": round(sum(r_vals) / len(r_vals), 4) if r_vals else 0.0,
            "median_r": round(statistics.median(r_vals), 4) if r_vals else 0.0,
            "largest_winner": round(max((t["pnl"] for t in wins), default=0.0), 2),
            "largest_loser": round(min((t["pnl"] for t in losses), default=0.0), 2),
            "max_consec_wins": max_cw,
            "max_consec_losses": max_cl,
            "long_trades": sum(1 for t in all_trades if t.get("side") == "BUY"),
            "short_trades": sum(1 for t in all_trades if t.get("side") == "SELL"),
            "max_drawdown": round(max_dd, 2),
            "picked_stocks": stock_results,
            "universe_screened": len(symbol_frames),
            "top_n": len(stock_results),
            "data_source": data_source,
            "selection_mode": "auto",
        }
    )
    return base
