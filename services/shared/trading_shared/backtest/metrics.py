"""Risk-adjusted metrics that do not treat trade-step equity as daily returns."""

from __future__ import annotations

from typing import Any

import math


def max_drawdown_pct(equity: list[float]) -> float:
    if not equity:
        return 0.0
    peak = equity[0]
    max_dd = 0.0
    for value in equity:
        if value > peak:
            peak = value
        if peak > 0:
            max_dd = max(max_dd, (peak - value) / peak * 100.0)
    return round(max_dd, 4)


def _pct_changes(equity: list[float]) -> list[float]:
    out: list[float] = []
    for i in range(1, len(equity)):
        prev = equity[i - 1]
        if prev and prev != 0:
            out.append((equity[i] - prev) / prev)
    return out


def sharpe_ratio(equity: list[float], *, periods_per_year: float, min_obs: int = 20) -> float | None:
    """Annualized Sharpe from an evenly spaced equity series (daily or bar). None if too short."""
    rets = _pct_changes(equity)
    if len(rets) < min_obs:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    std = math.sqrt(var) if var > 0 else 0.0
    if std <= 0:
        return None
    return round((mean / std) * math.sqrt(periods_per_year), 4)


def sortino_ratio(equity: list[float], *, periods_per_year: float, min_obs: int = 20) -> float | None:
    rets = _pct_changes(equity)
    if len(rets) < min_obs:
        return None
    mean = sum(rets) / len(rets)
    downside = [r for r in rets if r < 0]
    if len(downside) < 2:
        return None
    dmean = sum(downside) / len(downside)
    dvar = sum((r - dmean) ** 2 for r in downside) / (len(downside) - 1)
    dstd = math.sqrt(dvar) if dvar > 0 else 0.0
    if dstd <= 0:
        return None
    return round((mean / dstd) * math.sqrt(periods_per_year), 4)


def competition_score(row: dict[str, Any]) -> float:
    """Weighted robustness score. Higher is better. Losers still rank; 0 trades score 0.

    Weights favour OOS expectancy, PF, drawdown, and sample size over raw PnL.
    """
    trades = int(row.get("total_trades") or 0)
    if trades <= 0:
        return 0.0
    oos_exp = float(row.get("oos_expectancy") if row.get("oos_expectancy") is not None else row.get("expectancy") or 0)
    pf = float(row.get("profit_factor") or 0)
    dd = abs(float(row.get("max_drawdown") or 0))
    wr = float(row.get("win_rate") or 0)
    sharpe = row.get("sharpe")
    sample_penalty = 1.0 if trades >= 30 else (trades / 30.0)
    pf_term = max(min(pf, 3.0), 0.0)
    dd_term = max(0.0, 1.0 - min(dd, 40.0) / 40.0)
    exp_term = max(min(oos_exp / 20.0, 2.0), -2.0)
    wr_term = wr / 100.0
    sharpe_term = 0.0
    if isinstance(sharpe, (int, float)):
        sharpe_term = max(min(float(sharpe) / 2.0, 2.0), -1.0)
    raw = (
        0.30 * exp_term
        + 0.20 * pf_term
        + 0.20 * dd_term
        + 0.10 * wr_term
        + 0.10 * sharpe_term
        + 0.10 * sample_penalty
    )
    return round(raw * sample_penalty, 4)
