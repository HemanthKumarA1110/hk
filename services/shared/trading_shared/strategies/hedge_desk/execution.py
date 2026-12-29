"""Multi-leg execution. Protective buys fill before any short. No broker imports."""

from __future__ import annotations

import uuid
from typing import Any, Callable

from trading_shared.execution.paper_engine import order_charges, simulate_fill

PlaceFn = Callable[[dict[str, Any]], dict[str, Any]]


def _is_short(leg: dict[str, Any]) -> bool:
    return str(leg.get("side") or "").upper() == "SELL"


def paper_fill(leg: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    mark = float(leg.get("ltp") or 0)
    if mark <= 0:
        return {"ok": False, "reason": "No live price for paper leg"}
    fill = simulate_fill(leg["side"], mark, float(config.get("slippage_pct") or 0))
    brok, exch = order_charges(
        int(leg.get("qty") or 0),
        fill,
        brokerage=float(config.get("brokerage_per_order") or 0),
        charge_pct=float(config.get("charge_pct") or 0),
    )
    return {
        "ok": True,
        "fill": fill,
        "filled_qty": int(leg.get("qty") or 0),
        "charges": round(brok + exch, 2),
        "order_id": f"PAPER-{uuid.uuid4().hex[:10]}",
    }


def execute_entry(
    structure: dict[str, Any],
    *,
    fill_fn: PlaceFn,
    flatten_fn: PlaceFn | None = None,
) -> dict[str, Any]:
    """Buy hedges first. If a short is open and its hedge is not, flatten the short."""
    parent_id = structure.get("id") or f"HDG-{uuid.uuid4().hex[:12]}"
    legs = sorted(structure.get("legs") or [], key=lambda leg: (1 if _is_short(leg) else 0, str(leg.get("role"))))
    buys = [leg for leg in legs if not _is_short(leg)]
    sells = [leg for leg in legs if _is_short(leg)]
    if sells and not buys:
        return {"ok": False, "reason": "Naked short blocked", "parent_id": parent_id, "legs": []}
    filled: list[dict[str, Any]] = []
    hedge_qty = None
    for leg in buys:
        result = fill_fn(leg)
        if not result.get("ok"):
            _unwind(filled, flatten_fn or fill_fn)
            return {"ok": False, "reason": result.get("reason") or "Hedge leg failed", "parent_id": parent_id, "legs": filled}
        qty = int(result.get("filled_qty") or 0)
        if qty <= 0:
            _unwind(filled, flatten_fn or fill_fn)
            return {"ok": False, "reason": "Hedge leg unfilled", "parent_id": parent_id, "legs": filled}
        hedge_qty = qty if hedge_qty is None else min(hedge_qty, qty)
        filled.append(_apply_fill(leg, result, parent_id))
    for leg in sells:
        sized = {**leg, "qty": hedge_qty}
        result = fill_fn(sized)
        if not result.get("ok") or int(result.get("filled_qty") or 0) <= 0:
            _unwind(filled, flatten_fn or fill_fn)
            return {
                "ok": False,
                "reason": result.get("reason") or "Short leg failed and open legs were flattened",
                "parent_id": parent_id,
                "legs": filled,
                "recovery": "unwind",
            }
        filled.append(_apply_fill(sized, result, parent_id))
    open_shorts = [leg for leg in filled if _is_short(leg) and leg.get("status") == "filled"]
    open_hedges = [leg for leg in filled if not _is_short(leg) and leg.get("status") == "filled"]
    if open_shorts and not open_hedges:
        _unwind(filled, flatten_fn or fill_fn)
        return {"ok": False, "reason": "Unhedged short flattened", "parent_id": parent_id, "legs": filled}
    return {"ok": True, "parent_id": parent_id, "legs": filled}


def execute_exit(legs: list[dict[str, Any]], *, fill_fn: PlaceFn) -> dict[str, Any]:
    """Close shorts before selling hedges."""
    ordered = sorted(legs, key=lambda leg: (0 if _is_short(leg) else 1, str(leg.get("role"))))
    closed = []
    for leg in ordered:
        if str(leg.get("status")) != "filled":
            continue
        closing = {
            **leg,
            "side": "BUY" if _is_short(leg) else "SELL",
            "ltp": leg.get("ltp") or leg.get("entry"),
        }
        result = fill_fn(closing)
        if not result.get("ok"):
            if _is_short(leg):
                return {"ok": False, "reason": "Short close failed; hedges kept", "legs": closed}
            return {"ok": False, "reason": result.get("reason") or "Hedge close failed", "legs": closed}
        closed.append({**leg, "exit": result.get("fill"), "exit_order_id": result.get("order_id"), "status": "closed"})
    return {"ok": True, "legs": closed}


def _apply_fill(leg: dict[str, Any], result: dict[str, Any], parent_id: str) -> dict[str, Any]:
    return {
        **leg,
        "parent_id": parent_id,
        "leg_id": leg.get("leg_id") or f"LEG-{uuid.uuid4().hex[:8]}",
        "entry": float(result.get("fill") or 0),
        "filled_qty": int(result.get("filled_qty") or 0),
        "qty": int(result.get("filled_qty") or leg.get("qty") or 0),
        "charges": float(result.get("charges") or 0),
        "order_id": result.get("order_id"),
        "status": "filled",
    }


def _unwind(filled: list[dict[str, Any]], flatten_fn: PlaceFn) -> None:
    ordered = sorted(filled, key=lambda leg: (0 if _is_short(leg) else 1))
    for leg in ordered:
        if str(leg.get("status")) != "filled":
            continue
        cover = {
            **leg,
            "side": "BUY" if _is_short(leg) else "SELL",
            "ltp": leg.get("ltp") or leg.get("entry"),
        }
        result = flatten_fn(cover)
        if result.get("ok"):
            leg["status"] = "flattened"
            leg["exit"] = result.get("fill")
