"""Historical OHLCV helpers for brokers without a native candle SDK method.

Kotak Neo Trade API v2 does not expose historical candles in the official SDK.
We try the undocumented market-data historical endpoint when a session base URL
is available, then fall back to Yahoo Finance for NSE cash equities and indices.
F&O contracts return empty so callers can use DB / live-stream candles.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")

_YAHOO_INTERVAL = {
    "ONE_MINUTE": "1m",
    "1m": "1m",
    "1min": "1m",
    "THREE_MINUTE": "5m",  # Yahoo has no 3m
    "3m": "5m",
    "3min": "5m",
    "FIVE_MINUTE": "5m",
    "5m": "5m",
    "5min": "5m",
    "TEN_MINUTE": "15m",
    "10min": "15m",
    "FIFTEEN_MINUTE": "15m",
    "15m": "15m",
    "15min": "15m",
    "THIRTY_MINUTE": "30m",
    "30m": "30m",
    "30min": "30m",
    "ONE_HOUR": "60m",
    "60min": "60m",
    "1h": "60m",
    "ONE_DAY": "1d",
    "1d": "1d",
    "D": "1d",
}

_NEO_INTERVAL = {
    "ONE_MINUTE": "1min",
    "1m": "1min",
    "THREE_MINUTE": "3min",
    "3m": "3min",
    "FIVE_MINUTE": "5min",
    "5m": "5min",
    "TEN_MINUTE": "10min",
    "FIFTEEN_MINUTE": "15min",
    "15m": "15min",
    "THIRTY_MINUTE": "30min",
    "ONE_HOUR": "60min",
    "ONE_DAY": "D",
    "1d": "D",
}

_INDEX_YAHOO = {
    "NIFTY": "^NSEI",
    "NIFTY 50": "^NSEI",
    "NIFTY50": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "NIFTY BANK": "^NSEBANK",
    "SENSEX": "^BSESN",
}


def yahoo_ticker(symbol: str, exchange: str = "NSE") -> str | None:
    clean = str(symbol or "").upper().strip().replace("-EQ", "").replace(" ", "")
    if clean in _INDEX_YAHOO:
        return _INDEX_YAHOO[clean]
    # Skip F&O-looking symbols (options/futures — not Yahoo cash tickers)
    if re.search(r"\d{2}(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)", clean):
        return None
    if re.search(r"\d+(CE|PE)$", clean) or clean.endswith("FUT"):
        return None
    if not clean:
        return None
    suffix = ".BO" if str(exchange).upper().startswith("BSE") else ".NS"
    return f"{clean}{suffix}"


def _parse_date_bound(value: str, *, end: bool = False) -> datetime:
    text = str(value or "").strip()
    if not text:
        return datetime.now(IST)
    # Accept "YYYY-MM-DD" or "YYYY-MM-DD HH:MM"
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(text[: len(fmt) + 2].strip()[:19], fmt)
            dt = dt.replace(tzinfo=IST)
            if end and fmt == "%Y-%m-%d":
                dt = dt.replace(hour=15, minute=30)
            return dt
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST)
    except ValueError:
        return datetime.now(IST)


def angel_shaped_candles(rows: list[list[Any]]) -> dict[str, Any]:
    return {"status": True, "message": "SUCCESS", "data": rows}


async def fetch_yahoo_candles(
    *,
    symbol: str,
    exchange: str,
    interval: str,
    fromdate: str,
    todate: str,
    timeout: float = 30.0,
) -> list[list[Any]]:
    ticker = yahoo_ticker(symbol, exchange)
    if not ticker:
        return []
    y_interval = _YAHOO_INTERVAL.get(str(interval), "5m")
    start = _parse_date_bound(fromdate, end=False)
    end = _parse_date_bound(todate, end=True)
    period1 = int(start.astimezone(timezone.utc).timestamp())
    period2 = int(end.astimezone(timezone.utc).timestamp()) + 60
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
    params = {
        "period1": period1,
        "period2": period2,
        "interval": y_interval,
        "includePrePost": "false",
        "events": "div,splits",
    }
    headers = {"User-Agent": "trading-bot/1.0"}
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        response = await client.get(url, params=params, headers=headers)
        if response.status_code >= 400:
            logger.warning(
                "Yahoo candles HTTP %s for %s (%s..%s)",
                response.status_code,
                ticker,
                fromdate,
                todate,
            )
            return []
        payload = response.json()
    result = ((payload.get("chart") or {}).get("result") or [None])[0]
    if not result:
        return []
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []
    rows: list[list[Any]] = []
    for i, ts in enumerate(timestamps):
        try:
            o, h, l, c = opens[i], highs[i], lows[i], closes[i]
            if o is None or h is None or l is None or c is None:
                continue
            when = datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(IST)
            vol = volumes[i] if i < len(volumes) and volumes[i] is not None else 0
            rows.append(
                [
                    when.strftime("%Y-%m-%dT%H:%M:%S"),
                    float(o),
                    float(h),
                    float(l),
                    float(c),
                    float(vol),
                ]
            )
        except (TypeError, ValueError, IndexError):
            continue
    return rows


async def fetch_neo_historical_candles(
    *,
    base_url: str,
    auth_token: str,
    exchange: str,
    symboltoken: str,
    interval: str,
    fromdate: str,
    todate: str,
    timeout: float = 30.0,
) -> list[list[Any]]:
    """Best-effort call to Neo market-data historical endpoint (may be disabled)."""
    if not base_url or not auth_token or not symboltoken:
        return []
    segment = {
        "NSE": "nse_cm",
        "BSE": "bse_cm",
        "NFO": "nse_fo",
        "BFO": "bse_fo",
    }.get(str(exchange).upper(), "nse_cm")
    neo_interval = _NEO_INTERVAL.get(str(interval), "5min")
    start = _parse_date_bound(fromdate).strftime("%Y-%m-%d")
    end = _parse_date_bound(todate, end=True).strftime("%Y-%m-%d")
    root = str(base_url).rstrip("/")
    url = f"{root}/market-data/1.0/historical/details"
    params = {
        "neosymbol": f"{segment}|{symboltoken}",
        "fromdate": start,
        "todate": end,
        "interval": neo_interval,
    }
    headers = {
        "Authorization": str(auth_token),
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        response = await client.get(url, params=params, headers=headers)
        if response.status_code >= 400:
            logger.debug("Neo historical HTTP %s: %s", response.status_code, response.text[:200])
            return []
        payload = response.json()
    candles = payload.get("candles")
    if candles is None:
        data = payload.get("data")
        if isinstance(data, list):
            candles = data
        elif isinstance(data, dict):
            candles = data.get("candles") or data.get("data")
    if not isinstance(candles, list):
        return []
    rows: list[list[Any]] = []
    for row in candles:
        if isinstance(row, (list, tuple)) and len(row) >= 5:
            rows.append(
                [
                    row[0],
                    float(row[1]),
                    float(row[2]),
                    float(row[3]),
                    float(row[4]),
                    float(row[5]) if len(row) > 5 else 0.0,
                ]
            )
        elif isinstance(row, dict):
            try:
                rows.append(
                    [
                        row.get("timestamp") or row.get("time") or row.get("datetime"),
                        float(row.get("open") or row.get("o")),
                        float(row.get("high") or row.get("h")),
                        float(row.get("low") or row.get("l")),
                        float(row.get("close") or row.get("c")),
                        float(row.get("volume") or row.get("v") or 0),
                    ]
                )
            except (TypeError, ValueError):
                continue
    return rows
