"""Delta-band strike selection from an enriched chain."""

from __future__ import annotations

from typing import Any

from trading_shared.strategies.hedge_desk.chain import liquid


def pick_delta(
    rows: list[dict[str, Any]],
    *,
    option_type: str,
    delta_min: float,
    delta_max: float,
    config: dict[str, Any],
    strike_gt: float | None = None,
    strike_lt: float | None = None,
) -> dict[str, Any] | None:
    kind = option_type.upper()
    target = (float(delta_min) + float(delta_max)) / 2
    best: dict[str, Any] | None = None
    best_dist = 999.0
    for row in rows:
        if str(row.get("option_type")) != kind:
            continue
        if not liquid(row, config):
            continue
        strike = float(row.get("strike") or 0)
        if strike_gt is not None and strike <= strike_gt:
            continue
        if strike_lt is not None and strike >= strike_lt:
            continue
        delta = abs(float(row.get("delta") or 0))
        if delta < float(delta_min) or delta > float(delta_max):
            continue
        dist = abs(delta - target)
        if dist < best_dist:
            best = row
            best_dist = dist
    return best


def nearest_atm(rows: list[dict[str, Any]], option_type: str, spot: float, config: dict[str, Any]) -> dict[str, Any] | None:
    kind = option_type.upper()
    best = None
    best_dist = 1e18
    for row in rows:
        if str(row.get("option_type")) != kind or not liquid(row, config):
            continue
        dist = abs(float(row.get("strike") or 0) - spot)
        if dist < best_dist:
            best = row
            best_dist = dist
    return best
