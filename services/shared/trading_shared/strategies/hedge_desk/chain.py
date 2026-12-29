"""Normalize a live option chain and attach Greeks. Tokens and lot size stay on the row."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from trading_shared.market.scrip_master import index_strike_step, normalize_scrip_strike
from trading_shared.strategies.hedge_desk.greeks import greeks, implied_vol, years_to_expiry


def _option_type(row: dict[str, Any]) -> str:
    kind = str(row.get("option_type") or row.get("instrument_type") or "").upper()
    if kind in {"CE", "PE"}:
        return kind
    symbol = str(row.get("symbol") or row.get("tradingsymbol") or "").upper()
    if symbol.endswith("CE"):
        return "CE"
    if symbol.endswith("PE"):
        return "PE"
    return ""


def enrich_chain(chain: dict[str, Any], *, now: datetime | None = None, rate: float = 0.06) -> dict[str, Any]:
    spot = float(chain.get("spot") or 0)
    underlying = str(chain.get("underlying") or "NIFTY")
    expiry = chain.get("expiry") or ""
    t_years = years_to_expiry(expiry, now)
    step = int(chain.get("step") or index_strike_step(underlying))
    rows_in = chain.get("rows") or []
    if isinstance(rows_in, dict):
        rows_in = list(rows_in.values())
    rows: list[dict[str, Any]] = []
    for raw in rows_in:
        if not isinstance(raw, dict):
            continue
        kind = _option_type(raw)
        if kind not in {"CE", "PE"}:
            continue
        strike = raw.get("strike")
        strike = normalize_scrip_strike(float(strike or 0), spot)
        ltp = float(raw.get("ltp") or raw.get("last_price") or 0)
        bid = float(raw.get("bid") or raw.get("best_bid") or 0)
        ask = float(raw.get("ask") or raw.get("best_ask") or 0)
        iv = float(raw.get("iv") or 0)
        if iv > 3:
            iv = iv / 100.0
        if iv <= 0 and ltp > 0 and spot > 0 and strike > 0:
            iv = implied_vol(ltp, spot, strike, t_years, rate, kind)
        values = greeks(spot, strike, t_years, rate, iv or 0.01, kind)
        mid = ltp or values["price"]
        spread_pct = ((ask - bid) / mid * 100.0) if bid > 0 and ask > 0 and mid > 0 else 0.0
        rows.append(
            {
                "symbol": str(raw.get("symbol") or raw.get("tradingsymbol") or ""),
                "token": str(raw.get("token") or raw.get("symboltoken") or ""),
                "strike": strike,
                "option_type": kind,
                "ltp": round(mid, 2),
                "bid": round(bid, 2),
                "ask": round(ask, 2),
                "spread_pct": round(spread_pct, 2),
                "volume": float(raw.get("volume") or 0),
                "oi": float(raw.get("oi") or raw.get("open_interest") or 0),
                "expiry": expiry,
                "lot_size": int(raw.get("lot_size") or chain.get("lot_size") or 0),
                **values,
            }
        )
    lot_size = int(chain.get("lot_size") or 0)
    if lot_size <= 0:
        for row in rows:
            if int(row.get("lot_size") or 0) > 0:
                lot_size = int(row["lot_size"])
                break
    return {
        "underlying": underlying,
        "spot": spot,
        "expiry": expiry,
        "step": step,
        "lot_size": lot_size,
        "future": chain.get("future") or None,
        "rows": rows,
        "vix": chain.get("vix"),
    }


def liquid(row: dict[str, Any], config: dict[str, Any]) -> bool:
    if float(row.get("ltp") or 0) < float(config.get("min_premium") or 0):
        return False
    if float(row.get("oi") or 0) < float(config.get("min_oi") or 0):
        return False
    if float(row.get("volume") or 0) < float(config.get("min_volume") or 0):
        return False
    spread = float(row.get("spread_pct") or 0)
    max_spread = float(config.get("max_spread_pct") or 100)
    if spread > max_spread > 0 and float(row.get("bid") or 0) > 0:
        return False
    if not str(row.get("token") or "") and not str(row.get("symbol") or ""):
        return False
    return True
