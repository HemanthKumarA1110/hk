"""Black-Scholes price, IV, and Greeks. Does not use the placeholder IV helper."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def years_to_expiry(expiry: Any, now: datetime | None = None) -> float:
    if expiry is None or expiry == "":
        return 7 / 365
    if isinstance(expiry, (int, float)):
        return max(float(expiry), 1 / 365)
    text = str(expiry).strip()
    parsed = None
    for fmt in ("%Y-%m-%d", "%d%b%Y", "%d-%b-%Y", "%d%b%y"):
        try:
            parsed = datetime.strptime(text[:11] if fmt.startswith("%d") else text[:10], fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        return 7 / 365
    now = now or datetime.now(timezone.utc)
    days = (parsed.date() - now.date()).days
    return max(days, 0) / 365 if days > 0 else 1 / 365


def bs_price(spot: float, strike: float, t_years: float, rate: float, vol: float, option_type: str) -> float:
    kind = str(option_type or "CE").upper()
    if spot <= 0 or strike <= 0:
        return 0.0
    intrinsic = max(spot - strike, 0.0) if kind == "CE" else max(strike - spot, 0.0)
    if t_years <= 0 or vol <= 0:
        return intrinsic
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * vol * vol) * t_years) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    discount = math.exp(-rate * t_years)
    if kind == "CE":
        return spot * _norm_cdf(d1) - strike * discount * _norm_cdf(d2)
    return strike * discount * _norm_cdf(-d2) - spot * _norm_cdf(-d1)


def implied_vol(
    price: float,
    spot: float,
    strike: float,
    t_years: float,
    rate: float,
    option_type: str,
) -> float:
    if price <= 0 or spot <= 0 or strike <= 0 or t_years <= 0:
        return 0.0
    low, high = 0.01, 3.0
    for _ in range(60):
        mid = (low + high) / 2
        model = bs_price(spot, strike, t_years, rate, mid, option_type)
        if model > price:
            high = mid
        else:
            low = mid
    return round((low + high) / 2, 4)


def greeks(
    spot: float,
    strike: float,
    t_years: float,
    rate: float,
    vol: float,
    option_type: str,
) -> dict[str, float]:
    kind = str(option_type or "CE").upper()
    if spot <= 0 or strike <= 0 or t_years <= 0 or vol <= 0:
        intrinsic_delta = 1.0 if kind == "CE" and spot > strike else (-1.0 if kind == "PE" and spot < strike else 0.0)
        return {"delta": intrinsic_delta, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "iv": 0.0, "price": 0.0}
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * vol * vol) * t_years) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    pdf = _norm_pdf(d1)
    discount = math.exp(-rate * t_years)
    if kind == "CE":
        delta = _norm_cdf(d1)
        theta = (-(spot * pdf * vol) / (2 * sqrt_t) - rate * strike * discount * _norm_cdf(d2)) / 365
    else:
        delta = _norm_cdf(d1) - 1
        theta = (-(spot * pdf * vol) / (2 * sqrt_t) + rate * strike * discount * _norm_cdf(-d2)) / 365
    return {
        "delta": round(delta, 4),
        "gamma": round(pdf / (spot * vol * sqrt_t), 6),
        "theta": round(theta, 4),
        "vega": round(spot * pdf * sqrt_t / 100, 4),
        "iv": round(vol, 4),
        "price": round(bs_price(spot, strike, t_years, rate, vol, kind), 4),
    }
