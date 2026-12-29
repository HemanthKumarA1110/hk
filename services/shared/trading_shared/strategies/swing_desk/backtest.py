"""Portfolio swing backtest — multi-stock, multi-position, delivery costs."""

from __future__ import annotations

from collections import defaultdict

import pandas as pd

from trading_shared.backtest.types import BacktestTrade
from trading_shared.market.scrip_master import NIFTY50_SYMBOLS
from trading_shared.strategies.swing_desk.catalog import catalog_entry
from trading_shared.strategies.swing_desk.session import (
    WARMUP_BARS,
    enrich_swing_frame,
    position_notional,
    position_qty,
    swing_entry_cost,
    swing_exit_cost,
    swing_transaction_cost,
)
from trading_shared.strategies.swing_desk.strategies import get_strategy


def run_swing_portfolio_backtest(
    symbol_frames: dict[str, pd.DataFrame],
    strategy_code: str,
    *,
    initial_capital: float = 100_000.0,
    risk_pct: float = 0.75,
    max_open_positions: int = 5,
    ai_entry: bool = False,
    ai_exit: bool = False,
    use_next_day_execution: bool = True,
) -> dict:
    """Run long-only swing strategy across multiple symbols with concurrent position cap.

    When use_next_day_execution=True (default), signals are detected on bar close and
    filled at the next bar's open — avoids same-bar lookahead bias.
    """
    entry_meta = catalog_entry(strategy_code)
    if not entry_meta:
        raise ValueError(f"Unknown swing strategy code: {strategy_code}")

    strategy = get_strategy(strategy_code=strategy_code)
    prepared: dict[str, pd.DataFrame] = {}
    for symbol, df in symbol_frames.items():
        if len(df) >= WARMUP_BARS:
            prepared[symbol] = enrich_swing_frame(df)

    if not prepared:
        raise ValueError("No symbols with sufficient daily history (need ~210 bars).")

    max_len = max(len(df) for df in prepared.values())
    cash = initial_capital
    positions: dict[str, dict] = {}
    pending_entries: dict[str, object] = {}  # symbol -> signal (fill next open)
    last_exit_bar: dict[str, int] = {}
    cooldown_bars = int(getattr(strategy, "cooldown_bars", 0) or 0)
    trades: list[BacktestTrade] = []
    equity_curve: list[float] = []
    attribution: list[dict] = []

    for bar_idx in range(WARMUP_BARS, max_len):
        # --- fill pending entries at today's open (next-day execution) ---
        if use_next_day_execution and pending_entries:
            for symbol, signal in list(pending_entries.items()):
                if symbol in positions or len(positions) >= max_open_positions:
                    pending_entries.pop(symbol, None)
                    continue
                if cooldown_bars > 0 and symbol in last_exit_bar:
                    if bar_idx - int(last_exit_bar[symbol]) < cooldown_bars:
                        pending_entries.pop(symbol, None)
                        continue
                df = prepared.get(symbol)
                if df is None or bar_idx >= len(df):
                    pending_entries.pop(symbol, None)
                    continue
                row = df.iloc[bar_idx]
                entry = round(float(row["open"]), 2)
                if entry <= 0:
                    pending_entries.pop(symbol, None)
                    continue
                # Recenter stop relative to signal risk distance
                signal_risk = float(signal.entry) - float(signal.stoploss)
                stop = round(entry - signal_risk, 2) if signal_risk > 0 else float(signal.stoploss)
                if stop >= entry:
                    pending_entries.pop(symbol, None)
                    continue
                equity = cash + sum(
                    float(prepared[s].iloc[min(bar_idx, len(prepared[s]) - 1)]["close"]) * positions[s]["qty"]
                    for s in positions
                    if s in prepared
                )
                qty = position_qty(equity, entry, stop, risk_pct)
                notional = position_notional(qty, entry)
                entry_cost = swing_entry_cost(entry, qty)
                total_outlay = notional + entry_cost
                if qty <= 0 or total_outlay > cash:
                    unit_cost = entry * (1 + 0.0005)
                    affordable = int((cash * 0.99) // unit_cost) if unit_cost > 0 else 0
                    if affordable <= 0:
                        pending_entries.pop(symbol, None)
                        continue
                    qty = affordable
                    notional = position_notional(qty, entry)
                    entry_cost = swing_entry_cost(entry, qty)
                    total_outlay = notional + entry_cost
                cash -= total_outlay
                positions[symbol] = {
                    "entry_idx": bar_idx,
                    "entry_ts": str(row.get("timestamp", bar_idx)),
                    "entry_price": entry,
                    "qty": qty,
                    "stoploss": stop,
                    "initial_stop": stop,
                    "peak_close": entry,
                    "trailing_pct": signal.trailing_pct,
                    "use_chandelier": signal.use_chandelier,
                    "chandelier_atr_mult": signal.chandelier_atr_mult,
                    "max_hold_days": signal.max_hold_days,
                    "target": 0,
                    "strategy_code": strategy_code,
                    "signal_bar": bar_idx - 1,
                }
                pending_entries.pop(symbol, None)

        # --- exits ---
        for symbol in list(positions.keys()):
            df = prepared.get(symbol)
            if df is None or bar_idx >= len(df):
                continue
            pos = positions[symbol]
            row = df.iloc[bar_idx]
            exit_result = strategy.try_exit(pos, df, bar_idx)
            exit_price = None
            exit_reason = None
            if exit_result:
                exit_price, exit_reason = exit_result
            if ai_exit and exit_price is None:
                from trading_shared.ai.trade_reasoning import evaluate_dynamic_exit

                segment = df.iloc[max(0, bar_idx - 29) : bar_idx + 1]
                dynamic = evaluate_dynamic_exit(
                    engine="swing",
                    side="BUY",
                    entry=float(pos["entry_price"]),
                    stop=float(pos["stoploss"]),
                    target=float(pos.get("target")) if pos.get("target") else None,
                    strategy=strategy_code,
                    current=float(row["close"]),
                    candles=segment,
                    bars_held=bar_idx - int(pos.get("entry_idx") or bar_idx),
                    max_hold_days=int(pos.get("max_hold_days") or 60),
                    bar_time=row.get("timestamp", bar_idx),
                )
                if dynamic.get("should_exit") and dynamic.get("confidence_score", 0) >= 95:
                    exit_price = float(row["close"])
                    exit_reason = "ai_dynamic_exit"
                elif dynamic.get("should_tighten") and dynamic.get("revised_stop"):
                    pos["stoploss"] = dynamic["revised_stop"]
            if exit_price is None:
                continue
            gross = (exit_price - pos["entry_price"]) * pos["qty"]
            exit_cost = swing_exit_cost(exit_price, pos["qty"])
            entry_cost = swing_entry_cost(pos["entry_price"], pos["qty"])
            pnl = round(gross - entry_cost - exit_cost, 2)
            cash += exit_price * pos["qty"] - exit_cost
            notional = pos["entry_price"] * pos["qty"]
            hold_days = bar_idx - int(pos.get("entry_idx") or bar_idx)
            trades.append(
                BacktestTrade(
                    entry_ts=pos["entry_ts"],
                    exit_ts=str(row.get("timestamp", bar_idx)),
                    side="BUY",
                    symbol=symbol,
                    entry_price=pos["entry_price"],
                    exit_price=round(exit_price, 2),
                    qty=pos["qty"],
                    pnl=pnl,
                    return_pct=round(pnl / notional * 100, 2) if notional else 0.0,
                    stoploss=pos["stoploss"],
                    target=pos.get("target", 0),
                    exit_reason=str(exit_reason or ""),
                )
            )
            attribution.append(
                {
                    "symbol": symbol,
                    "strategy_code": strategy_code,
                    "exit_reason": exit_reason,
                    "hold_days": hold_days,
                    "pnl": pnl,
                    "signal_bar": pos.get("signal_bar"),
                }
            )
            last_exit_bar[symbol] = bar_idx
            del positions[symbol]

        equity = cash + sum(
            float(prepared[s].iloc[min(bar_idx, len(prepared[s]) - 1)]["close"]) * positions[s]["qty"]
            for s in positions
            if s in prepared
        )

        # --- entries (if slots available) ---
        available_slots = max_open_positions - len(positions) - (len(pending_entries) if use_next_day_execution else 0)
        if available_slots > 0:
            candidates: list[tuple[float, str, object]] = []
            for symbol, df in prepared.items():
                if symbol in positions or symbol in pending_entries or bar_idx >= len(df):
                    continue
                if cooldown_bars > 0 and symbol in last_exit_bar:
                    if bar_idx - int(last_exit_bar[symbol]) < cooldown_bars:
                        continue
                signal = strategy.try_entry(df, bar_idx, in_position=False)
                if signal:
                    if ai_entry:
                        from trading_shared.ai.trade_reasoning import evaluate_entry_confirmation

                        row = df.iloc[bar_idx]
                        segment = df.iloc[max(0, bar_idx - 19) : bar_idx + 1]
                        confirmation = evaluate_entry_confirmation(
                            strategy=strategy_code,
                            side="BUY",
                            entry=float(signal.entry),
                            stop=float(signal.stoploss),
                            target=None,
                            candles=segment,
                            timeframe="1d",
                            rsi=float(row.get("rsi14") or 50),
                            atr=float(row.get("atr14") or 0) or None,
                            vwap=float(row.get("close") or signal.entry),
                            volume_ratio=float(row.get("volume") or 1)
                            / max(float(row.get("vol_avg20") or 1), 1),
                        )
                        if confirmation.get("confidence_score", 100) < 20:
                            continue
                    score = float(df.iloc[bar_idx]["volume"])
                    candidates.append((score, symbol, signal))

            candidates.sort(key=lambda item: item[0], reverse=True)

            for _, symbol, signal in candidates[:available_slots]:
                if use_next_day_execution:
                    # Queue for next bar open fill
                    if bar_idx + 1 < len(prepared[symbol]):
                        pending_entries[symbol] = signal
                    continue

                df = prepared[symbol]
                row = df.iloc[bar_idx]
                entry = round(signal.entry, 2)
                qty = position_qty(equity, entry, signal.stoploss, risk_pct)
                notional = position_notional(qty, entry)
                entry_cost = swing_entry_cost(entry, qty)
                total_outlay = notional + entry_cost
                if qty <= 0 or total_outlay > cash:
                    unit_cost = entry * (1 + 0.0005)
                    affordable = int((cash * 0.99) // unit_cost) if unit_cost > 0 else 0
                    if affordable <= 0:
                        continue
                    qty = affordable
                    notional = position_notional(qty, entry)
                    entry_cost = swing_entry_cost(entry, qty)
                    total_outlay = notional + entry_cost

                cash -= total_outlay
                positions[symbol] = {
                    "entry_idx": bar_idx,
                    "entry_ts": str(row.get("timestamp", bar_idx)),
                    "entry_price": entry,
                    "qty": qty,
                    "stoploss": signal.stoploss,
                    "initial_stop": signal.stoploss,
                    "peak_close": entry,
                    "trailing_pct": signal.trailing_pct,
                    "use_chandelier": signal.use_chandelier,
                    "chandelier_atr_mult": signal.chandelier_atr_mult,
                    "max_hold_days": signal.max_hold_days,
                    "target": 0,
                    "strategy_code": strategy_code,
                }

        equity = cash + sum(
            float(prepared[s].iloc[min(bar_idx, len(prepared[s]) - 1)]["close"]) * positions[s]["qty"]
            for s in positions
            if s in prepared
        )
        equity_curve.append(round(equity, 2))

    # Flat remaining at last bar
    for symbol, pos in list(positions.items()):
        df = prepared.get(symbol)
        if df is None:
            continue
        row = df.iloc[-1]
        exit_price = float(row["close"])
        gross = (exit_price - pos["entry_price"]) * pos["qty"]
        exit_cost = swing_exit_cost(exit_price, pos["qty"])
        entry_cost = swing_entry_cost(pos["entry_price"], pos["qty"])
        pnl = round(gross - entry_cost - exit_cost, 2)
        cash += exit_price * pos["qty"] - exit_cost
        notional = pos["entry_price"] * pos["qty"]
        trades.append(
            BacktestTrade(
                entry_ts=pos["entry_ts"],
                exit_ts=str(row.get("timestamp", "end")),
                side="BUY",
                symbol=symbol,
                entry_price=pos["entry_price"],
                exit_price=round(exit_price, 2),
                qty=pos["qty"],
                pnl=pnl,
                return_pct=round(pnl / notional * 100, 2) if notional else 0.0,
                stoploss=pos["stoploss"],
                target=0,
                exit_reason="end_flat",
            )
        )
        attribution.append(
            {
                "symbol": symbol,
                "strategy_code": strategy_code,
                "exit_reason": "end_flat",
                "hold_days": (len(df) - 1) - int(pos.get("entry_idx") or 0),
                "pnl": pnl,
            }
        )
    positions.clear()

    final_capital = round(cash, 2)
    result = _build_result(
        initial_capital,
        final_capital,
        equity_curve,
        trades,
        strategy_code,
        entry_meta["label"],
        max_open_positions=max_open_positions,
        symbols_traded=len(prepared),
        ai_entry=ai_entry,
        ai_exit=ai_exit,
    )
    result["use_next_day_execution"] = use_next_day_execution
    result["attribution"] = attribution
    return result


def run_walk_forward_hooks(
    symbol_frames: dict[str, pd.DataFrame],
    strategy_code: str,
    *,
    train_bars: int = 180,
    test_bars: int = 60,
    step_bars: int = 60,
    initial_capital: float = 100_000.0,
    risk_pct: float = 0.75,
    max_open_positions: int = 5,
) -> dict:
    """
    Simple walk-forward split hook (no parameter optimization UI).
    Returns per-fold IS/OOS summaries for further analysis.
    """
    prepared = {s: enrich_swing_frame(df) for s, df in symbol_frames.items() if len(df) >= WARMUP_BARS}
    if not prepared:
        return {"folds": [], "note": "insufficient_data"}

    max_len = max(len(df) for df in prepared.values())
    folds = []
    start = WARMUP_BARS
    fold_id = 0
    while start + train_bars + test_bars <= max_len:
        train_end = start + train_bars
        test_end = train_end + test_bars
        train_frames = {s: df.iloc[:train_end].copy() for s, df in prepared.items() if len(df) >= train_end}
        test_frames = {s: df.iloc[:test_end].copy() for s, df in prepared.items() if len(df) >= test_end}
        try:
            is_res = run_swing_portfolio_backtest(
                train_frames,
                strategy_code,
                initial_capital=initial_capital,
                risk_pct=risk_pct,
                max_open_positions=max_open_positions,
            )
            oos_res = run_swing_portfolio_backtest(
                test_frames,
                strategy_code,
                initial_capital=initial_capital,
                risk_pct=risk_pct,
                max_open_positions=max_open_positions,
            )
            folds.append(
                {
                    "fold": fold_id,
                    "train_end": train_end,
                    "test_end": test_end,
                    "is_pnl": is_res["total_pnl"],
                    "is_trades": is_res["total_trades"],
                    "oos_pnl": oos_res["total_pnl"],
                    "oos_trades": oos_res["total_trades"],
                    "oos_win_rate": oos_res["win_rate"],
                    "oos_max_drawdown": oos_res["max_drawdown"],
                }
            )
        except Exception as exc:
            folds.append({"fold": fold_id, "error": str(exc)})
        fold_id += 1
        start += step_bars

    return {
        "folds": folds,
        "train_bars": train_bars,
        "test_bars": test_bars,
        "step_bars": step_bars,
        "note": "Walk-forward hooks only — no claim of profitability without reviewed OOS evidence.",
    }



def run_swing_universe_backtest(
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
    max_open_positions: int = 5,
    universe: list[str] | None = None,
    top_n: int | None = 15,
    evaluation_days: int | None = 60,
    ai_entry: bool = False,
    ai_exit: bool = False,
) -> dict:
    from datetime import datetime, timedelta

    from trading_shared.strategies.swing_desk.session import WARMUP_CALENDAR_DAYS
    from trading_shared.strategies.swing_desk.stock_picker import default_universe, rank_universe

    end = datetime.fromisoformat(to_date)
    start = datetime.fromisoformat(from_date)
    eval_span = max((end - start).days, int(evaluation_days or 0), 1)
    # EMA200 warmup is ~210 trading days (~320 calendar). Load warmup + evaluation
    # so the reported window is not consumed by indicator warm-up.
    load_from = end - timedelta(days=WARMUP_CALENDAR_DAYS + eval_span)

    symbols = universe or default_universe()
    symbol_frames: dict[str, pd.DataFrame] = {}
    frame_list: list[tuple[str, pd.DataFrame]] = []
    data_source = "demo"

    for symbol in symbols:
        try:
            token, resolved = loader.resolve_token(symbol, None)
            df, source = loader.load(
                user_id=user_id,
                symbol=resolved,
                token=token,
                exchange=exchange,
                interval=interval or "1d",
                from_date=load_from.date().isoformat(),
                to_date=to_date,
                use_demo_data=use_demo_data,
            )
            if len(df) >= WARMUP_BARS:
                symbol_frames[resolved] = df
                frame_list.append((resolved, df))
                data_source = source
        except Exception:
            continue

    if not symbol_frames:
        raise ValueError("No symbols with sufficient daily history for swing backtest.")

    ranked = rank_universe(frame_list, strategy_code) if len(frame_list) > 1 else []
    if ranked and top_n:
        pick_symbols = {row["symbol"] for row in ranked[: max(1, min(top_n, len(ranked)))]}
        symbol_frames = {sym: df for sym, df in symbol_frames.items() if sym in pick_symbols}

    if not symbol_frames:
        raise ValueError("Could not rank any symbols for the selected swing strategy.")

    result = run_swing_portfolio_backtest(
        symbol_frames,
        strategy_code,
        initial_capital=initial_capital,
        risk_pct=risk_pct,
        max_open_positions=max_open_positions,
        ai_entry=ai_entry,
        ai_exit=ai_exit,
    )

    if evaluation_days and evaluation_days > 0:
        eval_start = (end - timedelta(days=evaluation_days)).date()
        filtered = _trades_in_window(result["trades"], eval_start, end.date())
        daily_curve = list(result.get("equity_curve") or [])
        if filtered:
            result = _recompute_from_trades(
                result,
                filtered,
                initial_capital,
                strategy_code,
                result.get("strategy_label", strategy_code),
                max_open_positions,
                len(symbol_frames),
            )
        # Preserve engine daily MTM curve for Sharpe; trade-step curve is not daily.
        result["daily_equity_curve"] = daily_curve
        result["equity_frequency"] = "per_trade" if filtered else "daily"

    if ranked and top_n:
        pick_map = {row["symbol"]: row for row in ranked[:top_n]}
        enriched = []
        for row in result.get("picked_stocks") or []:
            meta = pick_map.get(row["symbol"], {})
            enriched.append({**row, **{k: v for k, v in meta.items() if k != "symbol"}})
        if not enriched:
            enriched = [
                {
                    "symbol": sym,
                    "score": pick_map.get(sym, {}).get("score"),
                    "screen_score": pick_map.get(sym, {}).get("screen_score"),
                    "preview_win_rate": pick_map.get(sym, {}).get("preview_win_rate"),
                    "total_trades": 0,
                    "win_rate": 0.0,
                    "total_pnl": 0.0,
                }
                for sym in symbol_frames
            ]
        result["picked_stocks"] = enriched

    result["data_source"] = data_source
    result["universe_screened"] = len(symbols)
    result["symbols_loaded"] = len(frame_list)
    result["symbols_traded"] = len(symbol_frames)
    result["top_n"] = len(symbol_frames)
    result["evaluation_days"] = evaluation_days
    result["selection_mode"] = "auto" if len(symbol_frames) > 1 else "single"
    return result


def _parse_trade_date(ts) -> object | None:
    if ts is None:
        return None
    try:
        return pd.to_datetime(ts, utc=True, format="mixed", errors="coerce").date()
    except Exception:
        return None


def _trades_in_window(trades: list[dict], start_date, end_date) -> list[dict]:
    filtered = []
    for trade in trades:
        exit_day = _parse_trade_date(trade.get("exit_ts"))
        if exit_day is None:
            continue
        if start_date <= exit_day <= end_date:
            filtered.append(trade)
    return filtered


def _recompute_from_trades(
    base: dict,
    trades: list[dict],
    initial_capital: float,
    strategy_code: str,
    strategy_label: str,
    max_open_positions: int,
    symbols_traded: int,
) -> dict:
    from trading_shared.backtest.types import BacktestTrade

    typed = [
        BacktestTrade(
            entry_ts=t["entry_ts"],
            exit_ts=t["exit_ts"],
            side=t["side"],
            symbol=t["symbol"],
            entry_price=t["entry_price"],
            exit_price=t["exit_price"],
            qty=t["qty"],
            pnl=t["pnl"],
            return_pct=t["return_pct"],
            stoploss=t.get("stoploss", 0),
            target=t.get("target", 0),
        )
        for t in trades
    ]
    total_pnl = round(sum(t.pnl for t in typed), 2)
    equity_curve = [initial_capital]
    running = initial_capital
    for t in sorted(typed, key=lambda x: str(x.exit_ts)):
        running += t.pnl
        equity_curve.append(round(running, 2))
    rebuilt = _build_result(
        initial_capital,
        round(initial_capital + total_pnl, 2),
        equity_curve,
        typed,
        strategy_code,
        strategy_label,
        max_open_positions=max_open_positions,
        symbols_traded=symbols_traded,
    )
    rebuilt["picked_stocks"] = base.get("picked_stocks")
    return rebuilt


def _build_result(
    initial_capital: float,
    capital: float,
    equity_curve: list[float],
    trades: list[BacktestTrade],
    strategy_code: str,
    strategy_label: str,
    *,
    max_open_positions: int,
    symbols_traded: int,
    ai_entry: bool = False,
    ai_exit: bool = False,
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
    per_symbol: dict[str, dict] = defaultdict(lambda: {"total_trades": 0, "total_pnl": 0.0, "wins": 0})
    for trade in trades:
        row = per_symbol[trade.symbol]
        row["total_trades"] += 1
        row["total_pnl"] = round(row["total_pnl"] + trade.pnl, 2)
        if trade.pnl > 0:
            row["wins"] += 1

    stock_summary = []
    for sym, row in sorted(per_symbol.items(), key=lambda item: item[1]["total_pnl"], reverse=True):
        tt = row["total_trades"]
        stock_summary.append(
            {
                "symbol": sym,
                "total_trades": tt,
                "win_rate": round(row["wins"] / tt * 100, 2) if tt else 0.0,
                "total_pnl": row["total_pnl"],
            }
        )

    avg_win = round(sum(t.pnl for t in wins) / len(wins), 2) if wins else 0.0
    avg_loss = round(sum(t.pnl for t in losses) / len(losses), 2) if losses else 0.0
    expectancy = round(total_pnl / len(trades), 2) if trades else 0.0

    # Sharpe: only annualize when the curve is approximately daily (>> trade count).
    # evaluation_days rebuilds a per-trade staircase; treating those steps as daily
    # returns and multiplying by sqrt(252) inflates Sharpe (e.g. 12+ on 11 trades).
    n_points = len(equity_curve)
    per_trade_curve = n_points > 0 and n_points <= max(len(trades) + 2, 3)
    sharpe_like = 0.0
    sharpe_annualized = 0.0
    if n_points > 2:
        rets = pd.Series(equity_curve).pct_change().dropna()
        rets = rets.replace([float("inf"), float("-inf")], pd.NA).dropna()
        std = float(rets.std(ddof=1) or 0) if len(rets) > 1 else 0.0
        mean_r = float(rets.mean()) if len(rets) else 0.0
        if std > 0:
            raw = mean_r / std
            sharpe_like = round(raw, 4)
            if not per_trade_curve:
                sharpe_annualized = round(raw * (252 ** 0.5), 4)
            else:
                sharpe_annualized = 0.0

    return {
        "initial_capital": initial_capital,
        "final_capital": round(capital, 2),
        "equity_curve": equity_curve,
        "trades": [t.to_dict() for t in trades],
        "total_trades": len(trades),
        "win_rate": round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
        "max_drawdown": round(max_dd, 2),
        "profit_factor": profit_factor,
        "total_pnl": total_pnl,
        "avg_trade_pnl": expectancy,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "expectancy": expectancy,
        "sharpe_like": sharpe_annualized if sharpe_annualized else sharpe_like,
        "sharpe_annualized": sharpe_annualized,
        "sharpe_period": sharpe_like,
        "equity_frequency": "per_trade" if per_trade_curve else "daily",
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(gross_loss, 2),
        "strategy_code": strategy_code,
        "strategy_label": strategy_label,
        "cost_model": (
            "brokerage 0.03% + slippage 0.02% per leg; STT 0.1% sell; "
            "exchange ~0.00345%; SEBI 0.0001%; stamp 0.015% buy; GST 18% on brokerage+exchange"
        ),
        "max_open_positions": max_open_positions,
        "symbols_traded": symbols_traded,
        "picked_stocks": stock_summary[:20],
        "ai_entry": ai_entry,
        "ai_exit": ai_exit,
        "disclaimer": "Metrics are historical simulation only — not a profitability claim.",
    }
