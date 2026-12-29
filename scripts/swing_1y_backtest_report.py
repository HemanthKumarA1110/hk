#!/usr/bin/env python3
"""
Run 1-year (last 365 calendar days, IST date window) swing backtests for:
  - SWING-EMA
  - SWING-RSI
  - SWING-BO-ATR

Uses existing swing desk backtest engine (`run_swing_universe_backtest`) and
computes additional metrics from returned `trades` + `equity_curve`.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo

import pandas as pd

from trading_shared.backtest.data_loader import BacktestDataLoader
from trading_shared.db.session import SessionLocal
from trading_shared.strategies.swing_desk.backtest import run_swing_universe_backtest
from trading_shared.strategies.swing_desk.session import swing_transaction_cost


IST = ZoneInfo("Asia/Kolkata")
SWING_CODES = ("SWING-EMA", "SWING-RSI", "SWING-BO-ATR")


def _parse_utc_date(ts) -> date | None:
    if ts is None:
        return None
    try:
        dt = pd.to_datetime(ts, utc=True, errors="coerce")
        if pd.isna(dt):
            return None
        return dt.date()
    except Exception:
        return None


def _compute_sharpe_sortino(equity_curve: list[float], *, annualize: bool = True) -> tuple[float, float]:
    eq = pd.Series(list(map(float, equity_curve)))
    rets = eq.pct_change().dropna()
    rets = rets.replace([math.inf, -math.inf], pd.NA).dropna()
    if len(rets) < 2:
        return 0.0, 0.0

    mean_r = float(rets.mean())
    std_r = float(rets.std(ddof=1) or 0.0)
    scale = (252**0.5) if annualize else 1.0
    sharpe = (mean_r / std_r) * scale if std_r > 0 else 0.0

    downside = rets[rets < 0]
    down_std = float(downside.std(ddof=1) or 0.0) if len(downside) > 1 else 0.0
    sortino = (mean_r / down_std) * scale if down_std > 0 else 0.0

    return round(sharpe, 4), round(sortino, 4)


def _recovery_period_bars(equity_curve: list[float]) -> int:
    eq = list(map(float, equity_curve))
    if len(eq) < 2:
        return 0

    # locate max drawdown peak->trough
    peak = eq[0]
    peak_idx = 0
    max_dd = 0.0
    trough_idx = 0
    peak_at_max = peak
    peak_idx_of_dd = 0

    for i, v in enumerate(eq):
        if v > peak:
            peak = v
            peak_idx = i
        if peak > 0:
            dd = (peak - v) / peak * 100.0
            if dd > max_dd:
                max_dd = dd
                trough_idx = i
                peak_at_max = peak
                peak_idx_of_dd = peak_idx

    # recover to peak level after trough
    recovery_idx = None
    for j in range(trough_idx + 1, len(eq)):
        if eq[j] >= peak_at_max:
            recovery_idx = j
            break

    if recovery_idx is None:
        return len(eq) - 1 - trough_idx
    return recovery_idx - trough_idx


def _max_win_loss_streaks(trades: list[dict]) -> tuple[int, int]:
    # trades sequence ordered by exit_ts
    def sort_key(t: dict) -> tuple[str, str]:
        d = _parse_utc_date(t.get("exit_ts"))
        return (d.isoformat() if d else "9999-12-31", str(t.get("exit_ts")))

    ordered = sorted(trades or [], key=sort_key)
    max_win = 0
    max_loss = 0
    cur_win = 0
    cur_loss = 0

    for t in ordered:
        pnl = float(t.get("pnl") or 0.0)
        if pnl > 0:
            cur_win += 1
            cur_loss = 0
        else:
            cur_loss += 1
            cur_win = 0
        max_win = max(max_win, cur_win)
        max_loss = max(max_loss, cur_loss)

    return max_win, max_loss


def _time_in_market_exposure(from_date: date, to_date: date, trades: list[dict]) -> tuple[float, float]:
    # Market exposure (fraction of business days with >=1 open position).
    bdays = pd.bdate_range(from_date, to_date, freq="B")
    if len(bdays) == 0:
        return 0.0, 1.0

    in_mkt_days: set[date] = set()
    for t in trades or []:
        e = _parse_utc_date(t.get("entry_ts"))
        x = _parse_utc_date(t.get("exit_ts"))
        if not e or not x:
            continue
        if x < from_date or e > to_date:
            continue

        start = max(from_date, e)
        end = min(to_date, x)
        if end < start:
            continue

        for d in pd.bdate_range(start, end, freq="B"):
            in_mkt_days.add(d.date())

    total = len(bdays)
    market_exposure = len(in_mkt_days) / total if total else 0.0
    cash_exposure = 1.0 - market_exposure
    return round(market_exposure, 6), round(cash_exposure, 6)


def _total_transaction_costs(trades: list[dict]) -> float:
    total = 0.0
    for t in trades or []:
        entry_price = float(t.get("entry_price") or 0.0)
        exit_price = float(t.get("exit_price") or 0.0)
        qty = int(t.get("qty") or 0)
        if qty <= 0:
            continue
        total += float(swing_transaction_cost(entry_price, exit_price, qty))
    return round(total, 2)


def compute_metrics(
    *,
    trades: list[dict],
    equity_curve: list[float],
    from_date: date,
    to_date: date,
    initial_capital: float,
) -> dict:
    trades = trades or []
    equity_curve = equity_curve or []

    final_capital = float(equity_curve[-1]) if equity_curve else float(initial_capital)
    total_pnl = final_capital - float(initial_capital)

    total_return_pct = (final_capital / initial_capital - 1.0) * 100.0 if initial_capital else 0.0
    years = max(((to_date - from_date).days) / 365.25, 1e-9)
    cagr_pct = ((final_capital / initial_capital) ** (1.0 / years) - 1.0) * 100.0 if initial_capital > 0 else 0.0

    sharpe, sortino = _compute_sharpe_sortino(equity_curve)
    recovery_period_bars = _recovery_period_bars(equity_curve)

    wins = [t for t in trades if float(t.get("pnl") or 0.0) > 0]
    losses = [t for t in trades if float(t.get("pnl") or 0.0) <= 0]
    win_rate_pct = (len(wins) / len(trades) * 100.0) if trades else 0.0

    avg_win = (sum(float(t.get("pnl") or 0.0) for t in wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(float(t.get("pnl") or 0.0) for t in losses) / len(losses)) if losses else 0.0

    gross_profit = sum(float(t.get("pnl") or 0.0) for t in wins)
    gross_loss = abs(sum(float(t.get("pnl") or 0.0) for t in losses))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (gross_profit if gross_profit else 0.0)

    expectancy = (total_pnl / len(trades)) if trades else 0.0

    # avg holding period (calendar days between entry/exit dates; daily bars => close approximation)
    hold_sum_days = 0
    hold_cnt = 0
    for t in trades:
        e = _parse_utc_date(t.get("entry_ts"))
        x = _parse_utc_date(t.get("exit_ts"))
        if not e or not x:
            continue
        hold_sum_days += (x - e).days
        hold_cnt += 1
    avg_holding_days = (hold_sum_days / hold_cnt) if hold_cnt else 0.0

    max_win_streak, max_loss_streak = _max_win_loss_streaks(trades)

    market_exposure_frac, cash_exposure_frac = _time_in_market_exposure(from_date, to_date, trades)

    entries_notional = sum(float(t.get("entry_price") or 0.0) * int(t.get("qty") or 0) for t in trades)
    exits_notional = sum(float(t.get("exit_price") or 0.0) * int(t.get("qty") or 0) for t in trades)
    traded_notional_avg = (entries_notional + exits_notional) / 2.0
    turnover = traded_notional_avg / float(initial_capital) if initial_capital else 0.0

    tx_cost_total = _total_transaction_costs(trades)

    # max drawdown % from equity curve
    max_dd_pct = 0.0
    peak = float(equity_curve[0]) if equity_curve else float(initial_capital)
    for v in equity_curve:
        v = float(v)
        if v > peak:
            peak = v
        if peak > 0:
            max_dd_pct = max(max_dd_pct, (peak - v) / peak * 100.0)

    return {
        "initial_capital": round(float(initial_capital), 2),
        "final_capital": round(float(final_capital), 2),
        "total_return_pct": round(float(total_return_pct), 4),
        "cagr_pct": round(float(cagr_pct), 4),
        "max_drawdown_pct": round(float(max_dd_pct), 4),
        "sharpe": float(sharpe),
        "sortino": float(sortino),
        "win_rate_pct": round(float(win_rate_pct), 4),
        "avg_win_pnl": round(float(avg_win), 4),
        "avg_loss_pnl": round(float(avg_loss), 4),
        "profit_factor": round(float(profit_factor), 4),
        "expectancy_pnl_per_trade": round(float(expectancy), 4),
        "num_trades": int(len(trades)),
        "avg_holding_days": round(float(avg_holding_days), 4),
        "max_win_streak": int(max_win_streak),
        "max_loss_streak": int(max_loss_streak),
        "recovery_period_bars": int(recovery_period_bars),
        "market_exposure_frac": float(market_exposure_frac),
        "cash_exposure_frac": float(cash_exposure_frac),
        "turnover": round(float(turnover), 6),
        "transaction_costs_total": float(tx_cost_total),
        "transaction_costs_pct_of_initial": round(float(tx_cost_total / float(initial_capital) * 100.0), 4) if initial_capital else 0.0,
        "total_pnl": round(float(total_pnl), 2),
    }


def _format_strategy_report(code: str, metrics: dict, data_meta: dict) -> str:
    return (
        f"Strategy: {code}\n"
        f"  Data source       : {data_meta.get('data_source') or 'n/a'}\n"
        f"  Trades            : {metrics['num_trades']}, Win rate: {metrics['win_rate_pct']}%\n"
        f"  Total return      : {metrics['total_pnl']:+,.2f} (={metrics['total_return_pct']}%) "
        f"CAGR: {metrics['cagr_pct']}%\n"
        f"  Max drawdown      : {metrics['max_drawdown_pct']}% "
        f"Sharpe: {metrics['sharpe']} Sortino: {metrics['sortino']}\n"
        f"  Avg winner/loser : {metrics['avg_win_pnl']:+.2f} / {metrics['avg_loss_pnl']:+.2f} "
        f"Profit factor: {metrics['profit_factor']}\n"
        f"  Expectancy        : {metrics['expectancy_pnl_per_trade']:+.2f} "
        f"Avg holding: {metrics['avg_holding_days']} days\n"
        f"  Streaks           : max win {metrics['max_win_streak']} / max loss {metrics['max_loss_streak']}\n"
        f"  Recovery          : {metrics['recovery_period_bars']} trading days (bars) to recover\n"
        f"  Exposure/cash     : market {metrics['market_exposure_frac']:.3f} "
        f"cash {metrics['cash_exposure_frac']:.3f}\n"
        f"  Turnover          : {metrics['turnover']:.4f}\n"
        f"  Transaction costs : {metrics['transaction_costs_total']:.2f} "
        f"({metrics['transaction_costs_pct_of_initial']}% of initial)\n"
    )


def main() -> int:
    user_id = int(os.environ.get("BACKTEST_USER_ID", "1"))
    capital = float(os.environ.get("BACKTEST_CAPITAL", "100000"))
    risk_pct = float(os.environ.get("BACKTEST_RISK_PCT", "0.75"))
    max_pos = int(os.environ.get("BACKTEST_MAX_POSITIONS", "5"))
    top_n = int(os.environ.get("BACKTEST_TOP_N", "10"))
    use_demo_data = os.environ.get("USE_DEMO_DATA", "0").lower() in {"1", "true", "yes"}

    to_date = datetime.now(IST).date()
    from_date = to_date - timedelta(days=365)
    evaluation_days = 365

    print("===SWING-1Y-BACKTEST REPORT===")
    print(
        f"IST dates: {from_date.isoformat()} -> {to_date.isoformat()} | "
        f"user={user_id} capital={capital} risk_pct={risk_pct} "
        f"max_open_positions={max_pos} top_n={top_n} use_demo={use_demo_data}",
        flush=True,
    )

    db = SessionLocal()
    loader = BacktestDataLoader(db)

    per_code: dict[str, dict] = {}
    combined_trades: list[dict] = []
    combined_equity_curves: list[list[float]] = []

    try:
        for code in SWING_CODES:
            print(f"\n--- Running {code} ---", flush=True)
            result = run_swing_universe_backtest(
                loader,
                user_id=user_id,
                strategy_code=code,
                exchange="NSE",
                interval="1d",
                from_date=from_date.isoformat(),
                to_date=to_date.isoformat(),
                use_demo_data=use_demo_data,
                initial_capital=capital,
                risk_pct=risk_pct,
                max_open_positions=max_pos,
                top_n=top_n,
                evaluation_days=evaluation_days,
                ai_entry=False,
                ai_exit=False,
            )

            trades = result.get("trades") or []
            trade_curve = result.get("equity_curve") or []
            daily_curve = result.get("daily_equity_curve") or trade_curve
            metrics = compute_metrics(
                trades=trades,
                equity_curve=trade_curve,
                from_date=from_date,
                to_date=to_date,
                initial_capital=capital,
            )
            annualize_daily = len(daily_curve) > len(trades) + 2
            metrics["sharpe"], metrics["sortino"] = _compute_sharpe_sortino(
                daily_curve, annualize=annualize_daily
            )
            # Drawdown from daily MTM is more honest than per-trade staircase
            if annualize_daily and daily_curve:
                peak = float(daily_curve[0])
                max_dd_pct = 0.0
                for v in daily_curve:
                    v = float(v)
                    if v > peak:
                        peak = v
                    if peak > 0:
                        max_dd_pct = max(max_dd_pct, (peak - v) / peak * 100.0)
                metrics["max_drawdown_pct"] = round(max_dd_pct, 4)

            per_code[code] = {
                "metrics": metrics,
                "data_meta": {
                    "data_source": result.get("data_source"),
                    "universe_screened": result.get("universe_screened"),
                    "symbols_loaded": result.get("symbols_loaded"),
                    "symbols_traded": result.get("symbols_traded"),
                    "top_n": result.get("top_n"),
                    "evaluation_days": result.get("evaluation_days"),
                },
            }

            combined_trades.extend(trades)
            combined_equity_curves.append(trade_curve)

            print(
                f"{code}: data_source={result.get('data_source')} trades={metrics['num_trades']} "
                f"total_return%={metrics['total_return_pct']} max_dd%={metrics['max_drawdown_pct']}",
                flush=True,
            )

        # combined view: sum equity curves (aligned by index) and compute metrics from combined trades.
        # This approximates a "multi-strategy allocation" but keeps all strategies independent.
        min_len = min((len(x) for x in combined_equity_curves), default=0)
        combined_equity = []
        if min_len > 0:
            for i in range(min_len):
                combined_equity.append(sum(curve[i] for curve in combined_equity_curves))

        combined_initial = capital * len(SWING_CODES)
        combined_metrics = compute_metrics(
            trades=combined_trades,
            equity_curve=combined_equity,
            from_date=from_date,
            to_date=to_date,
            initial_capital=combined_initial,
        )
        per_code["COMBINED"] = {"metrics": combined_metrics, "data_meta": {"note": "equity curves summed by index alignment"}}

        # Print human report
        print("\n==============================")
        for code in SWING_CODES:
            print(_format_strategy_report(code, per_code[code]["metrics"], per_code[code]["data_meta"]), end="")

        print("==============================")
        print("Combined view (sum equity curves + combined trades)")
        print(_format_strategy_report("COMBINED", per_code["COMBINED"]["metrics"], per_code["COMBINED"]["data_meta"]), end="")

        # Machine-friendly json (last line)
        payload = {k: {"metrics": v["metrics"], "data_meta": v["data_meta"]} for k, v in per_code.items()}
        print("\n===JSON===")
        print(json.dumps(payload, ensure_ascii=False))

        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

