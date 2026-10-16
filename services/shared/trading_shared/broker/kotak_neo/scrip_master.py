"""Download Kotak Neo scrip CSVs and normalize to Angel-shaped instrument rows."""

from __future__ import annotations

import csv
import io
import logging
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")

KOTAK_SCRIP_BASE = "https://lapi.kotaksecurities.com/wso2-scripmaster/v1/prod"
KOTAK_SEGMENTS = ("nse_cm", "nse_fo")

# Angel-compatible display names / subscribe names for index feeds
KOTAK_INDEX_META = {
    "NIFTY": {
        "token": "26000",
        "symbol": "Nifty 50",
        "name": "Nifty 50",
        "subscribe_token": "Nifty 50",
    },
    "BANKNIFTY": {
        "token": "26009",
        "symbol": "Nifty Bank",
        "name": "Nifty Bank",
        "subscribe_token": "Nifty Bank",
    },
}

# Map live-feed tk (name or numeric) → scrip token we store
KOTAK_INDEX_TK_ALIASES = {
    "Nifty 50": "26000",
    "Nifty Bank": "26009",
    "NIFTY": "26000",
    "BANKNIFTY": "26009",
    "26000": "26000",
    "26009": "26009",
}

_EXCH_MAP = {
    "nse_cm": "NSE",
    "bse_cm": "BSE",
    "nse_fo": "NFO",
    "bse_fo": "BFO",
    "cde_fo": "CDS",
    "mcx_fo": "MCX",
}

_EXPIRY_RE = re.compile(r"(\d{2})([A-Z]{3})(\d{2})")


def public_scrip_urls(as_of: datetime | None = None) -> dict[str, str]:
    """Best-effort public CSV URLs (no auth). Date folder is IST trading day."""
    day = (as_of or datetime.now(IST)).astimezone(IST).strftime("%Y-%m-%d")
    return {
        segment: f"{KOTAK_SCRIP_BASE}/{day}/transformed/{segment}.csv"
        for segment in KOTAK_SEGMENTS
    }


def urls_from_scrip_master_response(payload: Any) -> dict[str, str]:
    """Extract segment → URL from NeoAPI ``scrip_master()`` response."""
    if not isinstance(payload, dict):
        return {}
    paths = payload.get("filesPaths") or payload.get("filePaths") or payload.get("files_paths") or []
    out: dict[str, str] = {}
    for url in paths:
        text = str(url or "")
        name = urlparse(text).path.rsplit("/", 1)[-1].lower()
        if not name.endswith(".csv"):
            continue
        segment = name[:-4]
        if segment in KOTAK_SEGMENTS:
            out[segment] = text
    return out


def _cell(row: dict[str, Any], *names: str, default: str = "") -> str:
    for name in names:
        if name in row and row[name] is not None and str(row[name]).strip() != "":
            return str(row[name]).strip()
        # CSV headers sometimes include trailing spaces
        for key, value in row.items():
            if str(key).strip() == name and value is not None and str(value).strip() != "":
                return str(value).strip()
    return default


def _parse_expiry(row: dict[str, Any]) -> str:
    # Prefer pScripRefKey: NIFTY29SEP2627400.00CE / NIFTY29SEP26FUT
    ref = _cell(row, "pScripRefKey").upper()
    match = _EXPIRY_RE.search(ref)
    if match:
        return f"{match.group(1)}{match.group(2)}20{match.group(3)}"

    trd = _cell(row, "pTrdSymbol").upper()
    raw = _cell(row, "pExpiryDate", "lExpiryDate")
    try:
        ts = int(float(raw))
        if ts > 1_000_000_000:
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
            # Kotak unix fields can be year-stale; override Y/M from trading symbol when present
            ym = re.search(r"(\d{2})([A-Z]{3})", trd)
            if ym:
                year = 2000 + int(ym.group(1))
                month = datetime.strptime(ym.group(2), "%b").month
                dt = dt.replace(year=year, month=month)
            return dt.strftime("%d%b%Y").upper()
    except (TypeError, ValueError, OverflowError):
        pass
    return ""


def _parse_strike(row: dict[str, Any]) -> float:
    raw = _cell(row, "dStrikePrice;", "dStrikePrice", default="-1")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if value < 0:
        return 0.0
    return value


def _parse_lot(row: dict[str, Any]) -> int:
    for key in ("iLotSize", "lLotSize", "iBoardLotQty"):
        raw = _cell(row, key, default="")
        if not raw:
            continue
        try:
            lot = int(float(raw))
            if lot > 0:
                return lot
        except (TypeError, ValueError):
            continue
    return 1


def _index_underlying(symbol_name: str) -> str | None:
    name = (symbol_name or "").upper().strip()
    if name == "NIFTY":
        return "NIFTY"
    if name == "BANKNIFTY":
        return "BANKNIFTY"
    return None


def normalize_kotak_row(row: dict[str, Any]) -> dict[str, Any] | None:
    """Convert one Kotak CSV row to Angel OpenAPI scrip-master shape."""
    segment = _cell(row, "pExchSeg").lower()
    if segment not in KOTAK_SEGMENTS:
        return None

    token = _cell(row, "pSymbol")
    if not token:
        return None

    group = _cell(row, "pGroup").upper()
    inst_type = _cell(row, "pInstType", "pInstName").upper()
    symbol_name = _cell(row, "pSymbolName")
    trd_symbol = _cell(row, "pTrdSymbol") or symbol_name
    exch = _EXCH_MAP.get(segment, "NSE")

    # Cash indices (empty group, no inst type)
    underlying = _index_underlying(symbol_name)
    if segment == "nse_cm" and not group and not inst_type and underlying:
        meta = KOTAK_INDEX_META[underlying]
        return {
            "token": meta["token"],
            "symbol": meta["symbol"],
            "name": meta["name"],
            "exch_seg": "NSE",
            "instrumenttype": "AMXIDX",
            "expiry": "",
            "strike": 0.0,
            "lotsize": 1,
        }

    if segment == "nse_cm":
        if group and group != "EQ":
            return None
        symbol = trd_symbol
        if symbol and not symbol.endswith("-EQ") and group == "EQ":
            symbol = f"{symbol}-EQ"
        return {
            "token": token,
            "symbol": symbol,
            "name": symbol_name or _cell(row, "pDesc") or symbol,
            "exch_seg": exch,
            "instrumenttype": "",
            "expiry": "",
            "strike": 0.0,
            "lotsize": _parse_lot(row),
        }

    # Derivatives
    if inst_type not in {"OPTIDX", "OPTSTK", "FUTIDX", "FUTSTK"}:
        return None
    return {
        "token": token,
        "symbol": trd_symbol,
        "name": symbol_name,
        "exch_seg": exch,
        "instrumenttype": inst_type,
        "expiry": _parse_expiry(row),
        "strike": _parse_strike(row),
        "lotsize": _parse_lot(row),
    }


def normalize_kotak_csv_text(text: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text))
    records: list[dict[str, Any]] = []
    for row in reader:
        normalized = normalize_kotak_row(row)
        if normalized:
            records.append(normalized)
    return records


async def download_kotak_scrip_records(
    urls: dict[str, str] | None = None,
    *,
    timeout: float = 120.0,
) -> list[dict[str, Any]]:
    """Download and normalize nse_cm + nse_fo CSVs into Angel-shaped records."""
    targets = urls or public_scrip_urls()
    records: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        for segment in KOTAK_SEGMENTS:
            url = targets.get(segment)
            if not url:
                logger.warning("Kotak scrip URL missing for segment=%s", segment)
                continue
            response = await client.get(url)
            response.raise_for_status()
            chunk = normalize_kotak_csv_text(response.text)
            logger.info("Kotak scrip %s: %s instruments from %s", segment, len(chunk), url)
            records.extend(chunk)
    # Deduplicate by token+exchange (keep first)
    seen: set[tuple[str, str]] = set()
    unique: list[dict[str, Any]] = []
    for row in records:
        key = (str(row.get("token")), str(row.get("exch_seg")))
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return unique


def resolve_index_subscribe_token(token: str) -> str:
    """Map stored index token → Kotak HSM subscribe instrument_token."""
    for meta in KOTAK_INDEX_META.values():
        if meta["token"] == str(token):
            return meta["subscribe_token"]
    return str(token)


def resolve_tick_token(raw_tk: str) -> str:
    """Map Kotak live-feed tk to stored scrip token."""
    text = str(raw_tk or "").strip()
    return KOTAK_INDEX_TK_ALIASES.get(text, text)
