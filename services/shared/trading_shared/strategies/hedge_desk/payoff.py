"""Defined-risk payoff for the six hedge structures."""

from __future__ import annotations

from typing import Any


def _signed_qty(leg: dict[str, Any]) -> float:
    qty = abs(float(leg.get("qty") or 0))
    return qty if str(leg.get("side") or "BUY").upper() == "BUY" else -qty


def leg_pnl(leg: dict[str, Any], mark: float) -> float:
    entry = float(leg.get("entry") or 0)
    qty = abs(float(leg.get("qty") or 0))
    if str(leg.get("side") or "BUY").upper() == "SELL":
        return round((entry - float(mark)) * qty, 2)
    return round((float(mark) - entry) * qty, 2)


def combined_pnl(legs: list[dict[str, Any]], marks: dict[str, float] | None = None) -> float:
    total = 0.0
    marks = marks or {}
    for leg in legs:
        key = str(leg.get("leg_id") or leg.get("symbol") or "")
        mark = marks.get(key, leg.get("ltp", leg.get("entry")))
        total += leg_pnl(leg, float(mark or 0))
    charges = sum(float(leg.get("charges") or 0) for leg in legs)
    return round(total - charges, 2)


def structure_payoff(structure: dict[str, Any]) -> dict[str, Any]:
    """Max profit, max loss, and breakevens from filled (or quoted) leg prices."""
    code = str(structure.get("strategy") or "")
    legs = list(structure.get("legs") or [])
    qty = abs(float((legs[0].get("qty") if legs else 0) or 0))
    by_role = {str(leg.get("role") or ""): leg for leg in legs}

    def prem(role: str) -> float:
        leg = by_role.get(role) or {}
        return float(leg.get("entry") or leg.get("ltp") or 0)

    def strike(role: str) -> float:
        return float((by_role.get(role) or {}).get("strike") or 0)

    if code == "HEDGE-01":
        debit = prem("long_call") - prem("short_call")
        width = strike("short_call") - strike("long_call")
        return _bounded(debit * qty, (width - debit) * qty, [strike("long_call") + debit])
    if code == "HEDGE-02":
        debit = prem("long_put") - prem("short_put")
        width = strike("long_put") - strike("short_put")
        return _bounded(debit * qty, (width - debit) * qty, [strike("long_put") - debit])
    if code == "HEDGE-03":
        credit = prem("short_call") + prem("short_put") - prem("long_call") - prem("long_put")
        call_width = strike("long_call") - strike("short_call")
        put_width = strike("short_put") - strike("long_put")
        width = max(call_width, put_width)
        return _bounded((width - credit) * qty, credit * qty, [strike("short_put") - credit, strike("short_call") + credit])
    if code == "HEDGE-04":
        credit = prem("short_call") + prem("short_put") - prem("long_call") - prem("long_put")
        width = max(strike("long_call") - strike("short_call"), strike("short_put") - strike("long_put"))
        body = strike("short_call") or strike("short_put")
        return _bounded((width - credit) * qty, credit * qty, [body - credit, body + credit])
    if code == "HEDGE-05":
        debit = prem("long_call") + prem("long_put")
        body = strike("long_call") or strike("long_put")
        return {
            "max_loss": round(debit * qty, 2),
            "max_profit": None,
            "breakevens": [round(body - debit, 2), round(body + debit, 2)],
            "debit": round(debit, 2),
            "credit": 0.0,
        }
    if code == "HEDGE-06":
        future = by_role.get("future") or {}
        entry = float(future.get("entry") or future.get("ltp") or 0)
        side = str(future.get("side") or "BUY").upper()
        if side == "BUY":
            k = strike("protect_put")
            premium = prem("protect_put")
            max_loss = max((entry - k) + premium, premium) * qty
            breakeven = entry + premium
        else:
            k = strike("protect_call")
            premium = prem("protect_call")
            max_loss = max((k - entry) + premium, premium) * qty
            breakeven = entry - premium
        return {
            "max_loss": round(max_loss, 2),
            "max_profit": None,
            "breakevens": [round(breakeven, 2)],
            "debit": round(premium, 2),
            "credit": 0.0,
        }
    return {"max_loss": 0.0, "max_profit": 0.0, "breakevens": [], "debit": 0.0, "credit": 0.0}


def payoff_curve(structure: dict[str, Any], spots: list[float]) -> list[dict[str, float]]:
    """Expiry payoff of option legs plus futures linear PnL. Charges excluded."""
    points = []
    for spot in spots:
        total = 0.0
        for leg in structure.get("legs") or []:
            qty = _signed_qty(leg)
            entry = float(leg.get("entry") or leg.get("ltp") or 0)
            if str(leg.get("kind") or "option") == "future":
                total += (float(spot) - entry) * qty
                continue
            strike = float(leg.get("strike") or 0)
            kind = str(leg.get("option_type") or "CE").upper()
            intrinsic = max(spot - strike, 0.0) if kind == "CE" else max(strike - spot, 0.0)
            total += (intrinsic - entry) * qty
        points.append({"spot": round(float(spot), 2), "pnl": round(total, 2)})
    return points


def _bounded(max_loss: float, max_profit: float, breakevens: list[float]) -> dict[str, Any]:
    return {
        "max_loss": round(max(max_loss, 0.0), 2),
        "max_profit": round(max_profit, 2),
        "breakevens": [round(px, 2) for px in breakevens if px > 0],
        "debit": round(max_loss, 2) if max_loss > 0 and max_profit > 0 else 0.0,
        "credit": round(max_profit, 2) if max_profit > 0 and max_loss > 0 else 0.0,
    }
