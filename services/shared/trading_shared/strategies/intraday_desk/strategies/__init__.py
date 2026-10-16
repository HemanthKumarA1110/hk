"""Registry of intraday desk strategies."""

from __future__ import annotations

from typing import Any

from trading_shared.strategies.intraday_desk.catalog import catalog_entry
from trading_shared.strategies.intraday_desk.strategies.base import IntradayStrategy
from trading_shared.strategies.intraday_desk.strategies.orb import OpeningRangeBreakout
from trading_shared.strategies.intraday_desk.strategies.orb_vwap_adx import OrbVwapAdxFilter
from trading_shared.strategies.intraday_desk.strategies.vwap_orb_trend import VwapOrbTrendFilter

STRATEGY_INSTANCES: dict[str, IntradayStrategy] = {}


def get_strategy(
    strategy_code: str | None = None,
    strategy_id: str | None = None,
    params: dict[str, Any] | None = None,
) -> IntradayStrategy:
    if strategy_code:
        entry = catalog_entry(strategy_code)
        if not entry:
            raise ValueError(f"Unknown intraday strategy code: {strategy_code}")
        strategy_id = entry["id"]
    if strategy_id == "orb":
        # Fresh instance so current INTRA_ORB_DEFAULTS always apply.
        return OpeningRangeBreakout(params) if params else OpeningRangeBreakout()
    if strategy_id == "vwap_orb":
        return VwapOrbTrendFilter(params) if params else VwapOrbTrendFilter()
    if strategy_id == "orb_vwap_adx":
        return OrbVwapAdxFilter(params)
    if not strategy_id or strategy_id not in STRATEGY_INSTANCES:
        raise ValueError(f"Unknown intraday strategy: {strategy_id or strategy_code}")
    return STRATEGY_INSTANCES[strategy_id]
