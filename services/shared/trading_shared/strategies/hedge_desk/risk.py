"""Strategy risk. Config may only tighten the mandatory caps."""

from __future__ import annotations

from typing import Any

from trading_shared.strategies.hedge_desk.constants import clamp_config
from trading_shared.strategies.hedge_desk.payoff import structure_payoff


def risk_budget(config: dict[str, Any], realized_pnl: float) -> float:
    cfg = clamp_config(config)
    capital = float(cfg["virtual_capital"]) + min(float(realized_pnl), 0.0)
    return round(max(capital, 0.0) * float(cfg["risk_per_strategy_pct"]) / 100.0, 2)


def daily_loss_limit(config: dict[str, Any]) -> float:
    cfg = clamp_config(config)
    return round(float(cfg["virtual_capital"]) * float(cfg["max_daily_loss_pct"]) / 100.0, 2)


def size_lots(structure_one_lot: dict[str, Any], config: dict[str, Any], realized_pnl: float) -> int:
    payoff = structure_payoff(structure_one_lot)
    per_lot = float(payoff.get("max_loss") or 0)
    budget = risk_budget(config, realized_pnl)
    if per_lot <= 0 or budget <= 0 or per_lot > budget:
        return 0
    return max(int(budget // per_lot), 0)


def entry_blockers(
    *,
    config: dict[str, Any],
    state: dict[str, Any],
    open_count: int,
    expiry_today: bool,
    stale: bool,
    same_underlying_open: bool,
) -> list[str]:
    cfg = clamp_config(config)
    reasons = []
    if stale:
        reasons.append("Market data stale")
    if same_underlying_open:
        reasons.append("Underlying already has an open hedge")
    if open_count >= int(cfg["max_open_strategies"]):
        reasons.append("Maximum open strategies reached")
    limit = daily_loss_limit(cfg)
    if float(state.get("daily_pnl") or 0) <= -limit:
        reasons.append("Daily loss limit reached")
    profile = cfg["profile"]
    cap = int(cfg["scalp_max_entries"] if profile == "scalping" else cfg["intraday_max_entries"])
    if int(state.get("entries_today") or 0) >= cap:
        reasons.append("Entry count reached for this profile")
    if expiry_today:
        reasons.append("Expiry-day entries are disabled")
    if cfg["naked_selling"]:
        reasons.append("Naked selling is disabled")
    return reasons


def apply_risk_levels(structure: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    payoff = structure_payoff(structure)
    max_loss = float(payoff.get("max_loss") or 0)
    fraction = min(float(config.get("stop_loss_fraction_of_max_loss") or 1), 1.0)
    stop = -round(max_loss * fraction, 2)
    multiple = float(config.get("target_r_multiple") or 1.5)
    target = round(abs(stop) * multiple, 2)
    structure["payoff"] = payoff
    structure["max_loss"] = payoff["max_loss"]
    structure["max_profit"] = payoff["max_profit"]
    structure["breakevens"] = payoff["breakevens"]
    structure["stop_pnl"] = stop
    structure["target_pnl"] = target
    return structure
