"""Portfolio heat, sector concentration, and correlation filters."""

from __future__ import annotations

from typing import Any

import pandas as pd

from trading_shared.market.scrip_master import SECTOR_MAP
from trading_shared.strategies.swing_desk.config import (
    DEFAULT_CORR_LOOKBACK,
    DEFAULT_CORR_MAX,
    DEFAULT_HEAT_PCT,
    DEFAULT_SECTOR_MAX,
)


def position_risk_inr(position: dict[str, Any]) -> float:
    """Open risk = distance to stop * qty (long-only)."""
    entry = float(position.get("entry_price") or position.get("entry") or 0)
    stop = float(position.get("stoploss") or 0)
    qty = int(position.get("qty") or 0)
    if entry <= 0 or qty <= 0 or stop <= 0 or stop >= entry:
        return 0.0
    return (entry - stop) * qty


def portfolio_heat(
    positions: list[dict[str, Any]],
    equity: float,
    *,
    proposed_risk: float = 0.0,
) -> dict[str, Any]:
    open_risk = sum(position_risk_inr(p) for p in positions or [])
    total_risk = open_risk + max(proposed_risk, 0.0)
    heat_pct = (total_risk / equity * 100) if equity > 0 else 0.0
    return {
        "open_risk": round(open_risk, 2),
        "proposed_risk": round(proposed_risk, 2),
        "total_risk": round(total_risk, 2),
        "heat_pct": round(heat_pct, 3),
        "equity": round(equity, 2),
    }


def heat_allows(
    positions: list[dict[str, Any]],
    equity: float,
    proposed_risk: float,
    max_heat_pct: float = DEFAULT_HEAT_PCT,
) -> tuple[bool, dict[str, Any]]:
    info = portfolio_heat(positions, equity, proposed_risk=proposed_risk)
    ok = info["heat_pct"] <= float(max_heat_pct) + 1e-9
    info["allowed"] = ok
    info["max_heat_pct"] = float(max_heat_pct)
    if not ok:
        info["reject_reason"] = f"portfolio_heat_{info['heat_pct']:.2f}_gt_{max_heat_pct}"
    return ok, info


def sector_for(symbol: str) -> str:
    return SECTOR_MAP.get(symbol, "Other")


def sector_counts(positions: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for pos in positions or []:
        sector = sector_for(str(pos.get("symbol") or ""))
        counts[sector] = counts.get(sector, 0) + 1
    return counts


def sector_allows(
    symbol: str,
    positions: list[dict[str, Any]],
    max_per_sector: int = DEFAULT_SECTOR_MAX,
) -> tuple[bool, str]:
    sector = sector_for(symbol)
    counts = sector_counts(positions)
    current = counts.get(sector, 0)
    if current >= int(max_per_sector):
        return False, f"sector_{sector}_at_max_{max_per_sector}"
    return True, ""


def pairwise_correlation(a: pd.Series, b: pd.Series, lookback: int = DEFAULT_CORR_LOOKBACK) -> float | None:
    if a is None or b is None:
        return None
    ra = a.pct_change().dropna().tail(lookback)
    rb = b.pct_change().dropna().tail(lookback)
    n = min(len(ra), len(rb))
    if n < max(10, lookback // 2):
        return None
    aligned = pd.concat([ra.tail(n).reset_index(drop=True), rb.tail(n).reset_index(drop=True)], axis=1)
    aligned.columns = ["a", "b"]
    corr = float(aligned["a"].corr(aligned["b"]))
    if pd.isna(corr):
        return None
    return round(corr, 4)


def correlation_allows(
    symbol: str,
    symbol_closes: pd.Series,
    open_positions: list[dict[str, Any]],
    close_lookup: dict[str, pd.Series],
    *,
    max_corr: float = DEFAULT_CORR_MAX,
    lookback: int = DEFAULT_CORR_LOOKBACK,
) -> tuple[bool, str, list[dict[str, Any]]]:
    """Reject if proposed symbol correlates too highly with any open position."""
    details: list[dict[str, Any]] = []
    for pos in open_positions or []:
        other = str(pos.get("symbol") or "")
        if not other or other == symbol:
            continue
        other_closes = close_lookup.get(other)
        if other_closes is None:
            continue
        corr = pairwise_correlation(symbol_closes, other_closes, lookback=lookback)
        if corr is None:
            continue
        details.append({"with": other, "corr": corr})
        if corr >= float(max_corr):
            return False, f"corr_{corr:.2f}_with_{other}_ge_{max_corr}", details
    return True, "", details


def unrealized_pnl(positions: list[dict[str, Any]], price_lookup: dict[str, float]) -> float:
    total = 0.0
    for pos in positions or []:
        symbol = str(pos.get("symbol") or "")
        entry = float(pos.get("entry_price") or pos.get("entry") or 0)
        qty = int(pos.get("qty") or 0)
        mark = float(price_lookup.get(symbol) or pos.get("mark") or entry)
        if entry and qty:
            total += (mark - entry) * qty
    return round(total, 2)


def equity_with_unrealized(
    capital: float,
    realized_daily_pnl: float,
    positions: list[dict[str, Any]],
    price_lookup: dict[str, float],
) -> dict[str, Any]:
    u_pnl = unrealized_pnl(positions, price_lookup)
    # Session equity ≈ capital + realized today + unrealized on open
    equity = float(capital) + float(realized_daily_pnl) + u_pnl
    return {
        "equity": round(equity, 2),
        "capital": round(float(capital), 2),
        "realized_pnl": round(float(realized_daily_pnl), 2),
        "unrealized_pnl": u_pnl,
        "total_pnl": round(float(realized_daily_pnl) + u_pnl, 2),
    }
