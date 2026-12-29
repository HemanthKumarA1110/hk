"""Build the six structures. A missing hedge leg returns no structure."""

from __future__ import annotations

from typing import Any

from trading_shared.strategies.hedge_desk.constants import HEDGE_01, HEDGE_02, HEDGE_03, HEDGE_04, HEDGE_05, HEDGE_06
from trading_shared.strategies.hedge_desk.strikes import nearest_atm, pick_delta


def _leg(row: dict[str, Any], *, side: str, role: str, qty: int, kind: str = "option") -> dict[str, Any]:
    return {
        "role": role,
        "side": side,
        "kind": kind,
        "symbol": row.get("symbol"),
        "token": row.get("token"),
        "strike": row.get("strike"),
        "option_type": row.get("option_type"),
        "qty": int(qty),
        "ltp": float(row.get("ltp") or 0),
        "delta": row.get("delta"),
        "iv": row.get("iv"),
        "expiry": row.get("expiry"),
        "lot_size": row.get("lot_size"),
    }


def _qty(chain: dict[str, Any], lots: int) -> int:
    lot = int(chain.get("lot_size") or 0)
    if lot <= 0 or lots < 1:
        return 0
    return lot * int(lots)


def build_structure(code: str, chain: dict[str, Any], config: dict[str, Any], *, lots: int, bias: str = "") -> dict[str, Any] | None:
    rows = list(chain.get("rows") or [])
    qty = _qty(chain, lots)
    if qty <= 0:
        return None
    spot = float(chain.get("spot") or 0)
    if code == HEDGE_01:
        long_leg = pick_delta(rows, option_type="CE", delta_min=config["long_delta_min"], delta_max=config["long_delta_max"], config=config)
        if not long_leg:
            return None
        short_leg = pick_delta(
            rows, option_type="CE", delta_min=config["short_delta_min"], delta_max=config["short_delta_max"],
            config=config, strike_gt=float(long_leg["strike"]),
        )
        if not short_leg:
            return None
        legs = [_leg(long_leg, side="BUY", role="long_call", qty=qty), _leg(short_leg, side="SELL", role="short_call", qty=qty)]
    elif code == HEDGE_02:
        long_leg = pick_delta(rows, option_type="PE", delta_min=config["long_delta_min"], delta_max=config["long_delta_max"], config=config)
        if not long_leg:
            return None
        short_leg = pick_delta(
            rows, option_type="PE", delta_min=config["short_delta_min"], delta_max=config["short_delta_max"],
            config=config, strike_lt=float(long_leg["strike"]),
        )
        if not short_leg:
            return None
        legs = [_leg(long_leg, side="BUY", role="long_put", qty=qty), _leg(short_leg, side="SELL", role="short_put", qty=qty)]
    elif code == HEDGE_03:
        short_call = pick_delta(rows, option_type="CE", delta_min=config["condor_delta_min"], delta_max=config["condor_delta_max"], config=config)
        short_put = pick_delta(rows, option_type="PE", delta_min=config["condor_delta_min"], delta_max=config["condor_delta_max"], config=config)
        if not short_call or not short_put:
            return None
        long_call = pick_delta(
            rows, option_type="CE", delta_min=0.05, delta_max=float(config["condor_delta_min"]) - 0.01,
            config=config, strike_gt=float(short_call["strike"]),
        )
        long_put = pick_delta(
            rows, option_type="PE", delta_min=0.05, delta_max=float(config["condor_delta_min"]) - 0.01,
            config=config, strike_lt=float(short_put["strike"]),
        )
        if not long_call or not long_put:
            return None
        legs = [
            _leg(long_call, side="BUY", role="long_call", qty=qty),
            _leg(long_put, side="BUY", role="long_put", qty=qty),
            _leg(short_call, side="SELL", role="short_call", qty=qty),
            _leg(short_put, side="SELL", role="short_put", qty=qty),
        ]
    elif code == HEDGE_04:
        short_call = nearest_atm(rows, "CE", spot, config)
        short_put = nearest_atm(rows, "PE", spot, config)
        if not short_call or not short_put:
            return None
        step = float(chain.get("step") or 50)
        wing_call = _wing(rows, "CE", float(short_call["strike"]) + step * 2, config, higher=True)
        wing_put = _wing(rows, "PE", float(short_put["strike"]) - step * 2, config, higher=False)
        if not wing_call or not wing_put:
            return None
        legs = [
            _leg(wing_call, side="BUY", role="long_call", qty=qty),
            _leg(wing_put, side="BUY", role="long_put", qty=qty),
            _leg(short_call, side="SELL", role="short_call", qty=qty),
            _leg(short_put, side="SELL", role="short_put", qty=qty),
        ]
    elif code == HEDGE_05:
        call = nearest_atm(rows, "CE", spot, config)
        put = nearest_atm(rows, "PE", spot, config)
        if not call or not put:
            return None
        legs = [_leg(call, side="BUY", role="long_call", qty=qty), _leg(put, side="BUY", role="long_put", qty=qty)]
    elif code == HEDGE_06:
        future = chain.get("future") or {}
        if not future.get("symbol") or float(future.get("ltp") or 0) <= 0:
            return None
        side = "BUY" if str(bias).upper() != "BEARISH" else "SELL"
        if side == "BUY":
            protect = pick_delta(rows, option_type="PE", delta_min=config["protect_delta_min"], delta_max=config["protect_delta_max"], config=config)
            role = "protect_put"
        else:
            protect = pick_delta(rows, option_type="CE", delta_min=config["protect_delta_min"], delta_max=config["protect_delta_max"], config=config)
            role = "protect_call"
        if not protect:
            return None
        fut_lot = int(future.get("lot_size") or chain.get("lot_size") or 0)
        if fut_lot <= 0:
            return None
        fut_row = {"symbol": future["symbol"], "token": future.get("token"), "ltp": future["ltp"], "strike": 0, "option_type": "", "lot_size": fut_lot}
        legs = [
            _leg(protect, side="BUY", role=role, qty=fut_lot * lots),
            _leg(fut_row, side=side, role="future", qty=fut_lot * lots, kind="future"),
        ]
    else:
        return None
    if any(str(leg["side"]) == "SELL" for leg in legs) and not any(str(leg["side"]) == "BUY" for leg in legs):
        return None
    return {"strategy": code, "legs": legs, "lots": lots, "bias": bias}


def _wing(rows: list[dict], option_type: str, target: float, config: dict, *, higher: bool) -> dict | None:
    best = None
    best_dist = 1e18
    for row in rows:
        if str(row.get("option_type")) != option_type:
            continue
        strike = float(row.get("strike") or 0)
        if higher and strike < target:
            continue
        if not higher and strike > target:
            continue
        if float(row.get("oi") or 0) < float(config.get("min_oi") or 0):
            continue
        dist = abs(strike - target)
        if dist < best_dist:
            best = row
            best_dist = dist
    return best
