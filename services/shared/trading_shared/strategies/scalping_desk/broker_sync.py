"""Map Angel/Kotak position rows onto scalping desk state when the user squares off on the broker."""

from __future__ import annotations

from typing import Any


def _f(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _i(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def position_row_for_symbol(book: dict[str, Any] | None, symbol: str) -> dict[str, Any] | None:
    want = str(symbol or "").upper()
    if not want or not book:
        return None
    for row in book.get("data") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("tradingsymbol") or row.get("symbol") or "").upper() == want:
            return row
    return None


def position_netqty(row: dict[str, Any] | None) -> int:
    if not row:
        return 0
    net = _i(row.get("netqty") if row.get("netqty") not in (None, "") else row.get("quantity"))
    if net != 0:
        return net
    buy = _i(row.get("buyqty"))
    sell = _i(row.get("sellqty"))
    if buy or sell:
        return buy - sell
    return 0


def position_sell_avg(row: dict[str, Any] | None) -> float:
    if not row:
        return 0.0
    for key in ("sellavgprice", "avgsellprice", "sellavg", "avgnetprice"):
        val = _f(row.get(key))
        if val > 0:
            return val
    return 0.0


def position_realised_pnl(row: dict[str, Any] | None) -> float | None:
    if not row:
        return None
    for key in ("realised", "realized", "realisedprofit", "realizedpnl"):
        if row.get(key) not in (None, ""):
            return _f(row.get(key))
    pnl = row.get("pnl")
    if pnl not in (None, "") and position_netqty(row) <= 0:
        return _f(pnl)
    return None


def broker_flat_exit_mark(
    *,
    trade: dict[str, Any],
    row: dict[str, Any] | None,
    fo_ltp: float = 0.0,
) -> dict[str, Any]:
    """Choose exit premium + P&L when the broker book is already flat."""
    sell_avg = position_sell_avg(row)
    fo = float(fo_ltp or 0)
    current = float(trade.get("current_ltp") or 0)
    entry = float(trade.get("entry") or 0)
    if sell_avg > 0:
        exit_px = sell_avg
        source = "broker_sellavg"
    elif fo > 0:
        exit_px = fo
        source = "fo_tick_on_prune"
    elif current > 0:
        exit_px = current
        source = "desk_mark"
    else:
        exit_px = entry
        source = "entry_hold"

    realised = position_realised_pnl(row)
    return {
        "exit": round(float(exit_px), 2) if exit_px else None,
        "fill_source": source,
        "broker_realised": realised,
    }
