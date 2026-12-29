"""Rank Nifty 50 swing candidates using quality score + optional backtest preview."""

from __future__ import annotations

import pandas as pd

from trading_shared.market.scrip_master import NIFTY50_SYMBOLS
from trading_shared.strategies.swing_desk.scoring import score_candidate, score_swing_candidate
from trading_shared.strategies.swing_desk.session import WARMUP_BARS


def default_universe() -> list[str]:
    return list(NIFTY50_SYMBOLS)


def rank_universe(
    symbol_frames: list[tuple[str, pd.DataFrame]],
    strategy_code: str,
    *,
    use_backtest_score: bool = True,
    nifty_df: pd.DataFrame | None = None,
    score_min: float = 0.0,
) -> list[dict]:
    from trading_shared.strategies.swing_desk.backtest import run_swing_portfolio_backtest

    ranked: list[dict] = []
    for symbol, df in symbol_frames:
        detail = score_candidate(df, strategy_code, nifty_df=nifty_df)
        screen = float(detail["score"])
        if screen <= 0 or screen < score_min:
            continue

        score = screen
        win_rate = None
        profit_factor = None
        preview_pnl = None

        if use_backtest_score and len(df) >= WARMUP_BARS:
            try:
                preview = run_swing_portfolio_backtest(
                    {symbol: df},
                    strategy_code,
                    initial_capital=50_000,
                    risk_pct=0.75,
                    max_open_positions=1,
                )
                win_rate = preview["win_rate"]
                profit_factor = preview["profit_factor"]
                preview_pnl = preview["total_pnl"]
                trades = preview["total_trades"]
                if trades < 1:
                    continue
                if preview_pnl < 0:
                    continue
                if trades >= 2 and win_rate < 45:
                    continue
                if trades >= 2:
                    score = round(
                        win_rate * 0.5
                        + min(profit_factor, 4.0) * 14
                        + preview_pnl / 500
                        - preview["max_drawdown"] * 0.3
                        + screen * 0.12,
                        2,
                    )
                else:
                    score = round(win_rate * 0.45 + screen * 0.2, 2)
            except Exception:
                score = screen

        ranked.append(
            {
                "symbol": symbol,
                "score": score,
                "screen_score": round(screen, 2),
                "score_components": detail.get("components"),
                "rs": detail.get("rs"),
                "preview_win_rate": win_rate,
                "preview_profit_factor": profit_factor,
                "preview_pnl": preview_pnl,
            }
        )

    ranked.sort(key=lambda row: row["score"], reverse=True)

    if not ranked and use_backtest_score:
        for symbol, df in symbol_frames:
            detail = score_candidate(df, strategy_code, nifty_df=nifty_df)
            screen = float(detail["score"])
            if screen <= 0:
                continue
            ranked.append(
                {
                    "symbol": symbol,
                    "score": screen,
                    "screen_score": round(screen, 2),
                    "score_components": detail.get("components"),
                    "rs": detail.get("rs"),
                }
            )
        ranked.sort(key=lambda row: row["score"], reverse=True)

    return ranked


__all__ = [
    "default_universe",
    "rank_universe",
    "score_swing_candidate",
    "score_candidate",
]
