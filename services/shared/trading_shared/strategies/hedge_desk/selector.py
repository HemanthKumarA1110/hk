"""Auto picks the highest reward-to-risk eligible structure. Uncertain markets trade nothing."""

from __future__ import annotations

from typing import Any

from trading_shared.strategies.hedge_desk.constants import REGIME_STRATEGIES, REGIME_UNCERTAIN, STRATEGY_NAMES
from trading_shared.strategies.hedge_desk.payoff import structure_payoff
from trading_shared.strategies.hedge_desk.structures import build_structure


def score_structure(structure: dict[str, Any]) -> float:
    payoff = structure_payoff(structure)
    structure["payoff"] = payoff
    max_loss = float(payoff.get("max_loss") or 0)
    max_profit = payoff.get("max_profit")
    if max_loss <= 0:
        return 0.0
    if max_profit is None:
        return round(1.0 / max_loss, 6)
    if float(max_profit) <= 0:
        return 0.0
    liquidity = min(float(leg.get("oi") or 1) for leg in structure.get("legs") or [{"oi": 1}])
    return round((float(max_profit) / max_loss) * (1 + min(liquidity, 100000) / 100000), 4)


def select_strategy(
    *,
    regime: str,
    chain: dict[str, Any],
    config: dict[str, Any],
    lots: int,
    manual_code: str | None = None,
    bias: str = "",
) -> dict[str, Any] | None:
    enabled = config.get("enabled_strategies") or {}
    if manual_code:
        codes = (manual_code,)
    else:
        if regime == REGIME_UNCERTAIN or regime not in REGIME_STRATEGIES:
            return None
        codes = REGIME_STRATEGIES.get(regime) or ()
    best = None
    best_score = -1.0
    for code in codes:
        if not enabled.get(code, False):
            continue
        structure_bias = bias
        if code == "HEDGE-06" and not structure_bias:
            structure_bias = "BULLISH" if regime == "STRONG_BULLISH" else "BEARISH"
        built = build_structure(code, chain, config, lots=lots, bias=structure_bias)
        if not built:
            continue
        built["name"] = STRATEGY_NAMES.get(code, code)
        value = score_structure(built)
        if value > best_score:
            best = built
            best_score = value
    if best is not None:
        best["score"] = best_score
    return best
