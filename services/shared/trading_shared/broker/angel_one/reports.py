"""Build Angel One Reports & Statements payloads from SmartAPI.

Official SmartAPI does not expose ledger, historical fund transactions,
trading insights, or tax P&L downloads. Those catalog entries are marked
unavailable. Available sections use live broker endpoints only.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from trading_shared.broker.angel_one.account_snapshot import (
    normalize_orders,
    normalize_trades,
)
from trading_shared.broker.angel_one.funds import parse_rms_funds

ANGEL_APP_REPORTS_URL = "https://www.angelone.in/login/"

# Catalog mirrors Angel One Account → Reports and Statements.
REPORT_CATALOG: list[dict[str, Any]] = [
    {
        "id": "statement_ledger",
        "label": "Statement (Ledger)",
        "available": False,
        "source": None,
        "reason": (
            "Angel One SmartAPI does not expose ledger / statement endpoints. "
            "Download from the Angel One app or website under Account → Statements/Ledger."
        ),
    },
    {
        "id": "trades_and_charges",
        "label": "Trades and Charges",
        "available": True,
        "source": "getTradeBook + estimateCharges",
        "scope": "today",
        "note": (
            "Trade book is current trading day only. Charge estimates use Angel's "
            "Brokerage Calculator API on today's fills (not an official tax/charge statement)."
        ),
    },
    {
        "id": "order_history",
        "label": "Order History Report",
        "available": True,
        "source": "getOrderBook",
        "scope": "today",
        "note": "Order book is current trading day only. Historical order history is not in SmartAPI.",
    },
    {
        "id": "profit_and_loss",
        "label": "Profit and Loss",
        "available": True,
        "source": "getPosition + getAllHolding",
        "scope": "live",
        "note": (
            "Live day positions (realised/unrealised) and holdings P&L. "
            "Tax P&L / capital-gains statements are app-only and not available via SmartAPI."
        ),
    },
    {
        "id": "trading_insights",
        "label": "Trading Insights",
        "available": False,
        "source": None,
        "reason": (
            "Trading Insights is an Angel One app feature with no public SmartAPI endpoint."
        ),
    },
    {
        "id": "fund_transactions",
        "label": "Fund Transactions",
        "available": True,
        "source": "getRMS",
        "scope": "snapshot",
        "note": (
            "SmartAPI exposes the current funds/margins snapshot only — not a historical "
            "pay-in / pay-out transaction ledger. Use Angel One app for fund transaction history."
        ),
    },
    {
        "id": "download_reports",
        "label": "Download Reports",
        "available": True,
        "source": "client_csv_export",
        "scope": "available_sections",
        "note": (
            "Official Angel PDF/CSV statement downloads are not exposed via SmartAPI. "
            "This app can export CSV of sections that SmartAPI does return."
        ),
    },
]


def _float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int = 0) -> int:
    return int(_float(value, default))


def _as_list(payload: dict[str, Any] | None) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        # getAllHolding wraps holdings inside data.holdings
        holdings = data.get("holdings")
        if isinstance(holdings, list):
            return [row for row in holdings if isinstance(row, dict)]
    return []


def normalize_pnl_positions(rows: list[dict] | None) -> list[dict]:
    """Include flat day positions that still carry realised P&L."""
    result: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        qty = _int(row.get("netqty") or row.get("quantity"))
        if qty == 0:
            qty = _int(row.get("buyqty")) - _int(row.get("sellqty"))
        realised = _float(row.get("realised") or row.get("realized"))
        unrealised = _float(row.get("unrealised") or row.get("unrealized"))
        pnl = _float(row.get("pnl"), default=realised + unrealised)
        if qty == 0 and realised == 0 and unrealised == 0 and pnl == 0:
            continue
        result.append(
            {
                "symbol": row.get("tradingsymbol") or row.get("symbol"),
                "qty": qty,
                "avg_price": _float(row.get("averageprice") or row.get("avgprice")),
                "ltp": _float(row.get("ltp")),
                "pnl": pnl,
                "realised": realised,
                "unrealised": unrealised,
                "product": row.get("producttype") or row.get("product"),
                "exchange": row.get("exchange"),
                "type": "position",
            }
        )
    return result


def normalize_holdings_pnl(rows: list[dict] | None, totals: dict[str, Any] | None = None) -> dict[str, Any]:
    enriched: list[dict] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        qty = _int(raw.get("quantity") or raw.get("qty"))
        if qty == 0:
            continue
        enriched.append(
            {
                "symbol": raw.get("tradingsymbol") or raw.get("symbol"),
                "qty": qty,
                "avg_price": _float(raw.get("averageprice") or raw.get("avgprice")),
                "ltp": _float(raw.get("ltp")),
                "pnl": _float(raw.get("profitandloss") or raw.get("pnl")),
                "pnl_pct": _float(raw.get("pnlpercentage") or raw.get("pnl_pct")),
                "current_value": _float(raw.get("currentvalue")),
                "exchange": raw.get("exchange"),
                "type": "holding",
                "product": raw.get("product") or raw.get("producttype") or "DELIVERY",
            }
        )
    total_pnl = sum(_float(h.get("pnl")) for h in enriched)
    if isinstance(totals, dict) and totals.get("totalprofitandloss") not in (None, ""):
        total_pnl = _float(totals.get("totalprofitandloss"), default=total_pnl)
    return {
        "holdings": enriched,
        "total_pnl": total_pnl,
        "total_pnl_pct": _float((totals or {}).get("totalpnlpercentage")),
    }


def build_charge_orders_from_trades(trades_raw: list[dict]) -> list[dict]:
    """Map trade-book rows to estimateCharges order payloads."""
    orders: list[dict] = []
    for row in trades_raw:
        token = str(row.get("symboltoken") or row.get("token") or "").strip()
        symbol = str(row.get("tradingsymbol") or row.get("symbol") or "").strip()
        if not token or not symbol:
            continue
        qty = _int(row.get("quantity") or row.get("fillsize") or row.get("qty"))
        price = _float(row.get("price") or row.get("fillprice") or row.get("averageprice"))
        if qty <= 0 or price <= 0:
            continue
        orders.append(
            {
                "product_type": str(row.get("producttype") or row.get("product") or "INTRADAY"),
                "transaction_type": str(row.get("transactiontype") or row.get("side") or "BUY"),
                "quantity": str(qty),
                "price": str(price),
                "exchange": str(row.get("exchange") or "NSE"),
                "symbol_name": symbol,
                "token": token,
            }
        )
    return orders


def empty_reports_payload(*, connected: bool, message: str | None) -> dict[str, Any]:
    return {
        "connected": connected,
        "message": message,
        "fetched_at": None,
        "catalog": REPORT_CATALOG,
        "angel_app_url": ANGEL_APP_REPORTS_URL,
        "order_history": {"orders": [], "scope": "today"},
        "trades_and_charges": {
            "trades": [],
            "charges_summary": None,
            "charges": [],
            "charges_available": False,
            "charges_message": None,
            "scope": "today",
        },
        "profit_and_loss": {
            "positions": [],
            "holdings": [],
            "positions_pnl": 0.0,
            "holdings_pnl": 0.0,
            "holdings_pnl_pct": None,
            "total_pnl": 0.0,
            "scope": "live",
        },
        "fund_transactions": {
            "historical_available": False,
            "funds": {},
            "scope": "snapshot",
            "message": (
                "Historical fund transactions are not available via SmartAPI. "
                "Showing current RMS funds snapshot when connected."
            ),
        },
        "downloads": {
            "official_statements_available": False,
            "exportable_sections": [
                "order_history",
                "trades_and_charges",
                "profit_and_loss",
                "fund_transactions",
            ],
            "message": (
                "Official Angel statement PDFs/CSVs are app-only. "
                "Export CSV for SmartAPI-backed sections from this page."
            ),
        },
    }


def build_reports_payload(
    *,
    orders_resp: dict[str, Any],
    trades_resp: dict[str, Any],
    positions_resp: dict[str, Any],
    holdings_resp: dict[str, Any],
    funds_resp: dict[str, Any],
    charges_resp: dict[str, Any] | None = None,
    charges_error: str | None = None,
) -> dict[str, Any]:
    orders_raw = _as_list(orders_resp)
    trades_raw = _as_list(trades_resp)
    positions_raw = _as_list(positions_resp)

    holdings_data = holdings_resp.get("data") if isinstance(holdings_resp, dict) else None
    holdings_totals: dict[str, Any] | None = None
    if isinstance(holdings_data, dict):
        holdings_raw = [row for row in (holdings_data.get("holdings") or []) if isinstance(row, dict)]
        holdings_totals = {
            "totalprofitandloss": holdings_data.get("totalprofitandloss"),
            "totalpnlpercentage": holdings_data.get("totalpnlpercentage"),
        }
    else:
        holdings_raw = _as_list(holdings_resp)

    positions = normalize_pnl_positions(positions_raw)
    holdings_block = normalize_holdings_pnl(holdings_raw, holdings_totals)
    positions_pnl = sum(_float(p.get("pnl")) for p in positions)
    holdings_pnl = _float(holdings_block.get("total_pnl"))

    funds_parsed = parse_rms_funds(funds_resp if isinstance(funds_resp, dict) else {})

    charges_summary = None
    charges_rows: list[dict] = []
    charges_available = False
    charges_message = charges_error
    if isinstance(charges_resp, dict) and not charges_error:
        data = charges_resp.get("data")
        if isinstance(data, dict):
            charges_summary = data.get("summary")
            raw_charges = data.get("charges")
            if isinstance(raw_charges, list):
                charges_rows = [c for c in raw_charges if isinstance(c, dict)]
            charges_available = True
        elif charges_resp.get("status") is False:
            charges_message = charges_resp.get("message") or "Charge estimate unavailable"

    payload = empty_reports_payload(connected=True, message=None)
    payload["fetched_at"] = datetime.now(timezone.utc).isoformat()
    payload["order_history"] = {
        "orders": normalize_orders(orders_raw),
        "scope": "today",
        "count": len(orders_raw),
    }
    payload["trades_and_charges"] = {
        "trades": normalize_trades(trades_raw),
        "charges_summary": charges_summary,
        "charges": charges_rows,
        "charges_available": charges_available,
        "charges_message": charges_message,
        "scope": "today",
        "count": len(trades_raw),
    }
    payload["profit_and_loss"] = {
        "positions": positions,
        "holdings": holdings_block["holdings"],
        "positions_pnl": positions_pnl,
        "holdings_pnl": holdings_pnl,
        "holdings_pnl_pct": holdings_block.get("total_pnl_pct"),
        "total_pnl": positions_pnl + holdings_pnl,
        "scope": "live",
    }
    payload["fund_transactions"] = {
        "historical_available": False,
        "funds": funds_parsed.get("data") or {},
        "funds_status": bool(funds_parsed.get("status")),
        "funds_message": funds_parsed.get("message"),
        "scope": "snapshot",
        "message": (
            "Historical fund transactions are not available via SmartAPI. "
            "Showing current RMS funds snapshot."
        ),
    }
    return payload
