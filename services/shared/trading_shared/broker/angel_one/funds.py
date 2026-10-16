"""Parse Angel One RMS / funds API payloads."""

from __future__ import annotations

from typing import Any


def parse_rms_funds(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize Angel One / Kotak Neo RMS response for the dashboard."""
    data = raw.get("data")
    if isinstance(data, list):
        data = data[0] if data else {}
    if not isinstance(data, dict):
        # Kotak limits often returns a flat object (Net, CollateralValue, …)
        data = raw if isinstance(raw, dict) else {}
        # Drop top-level envelope keys if we fell back to the whole payload
        if "data" in data and isinstance(data.get("data"), dict):
            data = data["data"]

    available = _first_numeric(
        data,
        "availablecash",
        "availableCash",
        "availablemargin",
        "availableMargin",
        "availablelimitmargin",
        "availableLimitMargin",
        "CashMarginAvailable",
        "MarginAvailable",
        "NetAvailable",
        "netAvailable",
        "avlCash",
        "AvlCash",
        "Net",
        "net",
        "NotionalCash",
        "CollateralValue",
    )

    normalized = dict(data)
    if available is not None:
        normalized["availablecash"] = available

    return {
        "status": _api_success(raw if isinstance(raw, dict) else {"status": True}),
        "message": raw.get("message") if isinstance(raw, dict) else None,
        "data": normalized,
    }


def _api_success(raw: dict[str, Any]) -> bool:
    if "success" in raw:
        return bool(raw["success"])
    if "stat" in raw:
        # Kotak Neo: {"stat": "Ok", "stCode": 200, "Net": "..."}
        return str(raw.get("stat") or "").lower() in {"ok", "success", "true", "1"}
    if "status" in raw:
        return bool(raw["status"])
    # Flat Kotak limits payload with Net and no status field
    if any(k in raw for k in ("Net", "net", "CashMarginAvailable", "availablecash")):
        return True
    return True


def _first_numeric(data: dict[str, Any], *keys: str) -> float | None:
    lowered = {str(k).lower(): v for k, v in data.items()}
    for key in keys:
        value = data.get(key)
        if value is None or value == "":
            value = lowered.get(str(key).lower())
        if value is None or value == "":
            continue
        try:
            amount = float(value)
        except (TypeError, ValueError):
            continue
        # Skip zero placeholders so later keys (e.g. Net after NotionalCash=0) can win.
        if amount == 0:
            continue
        return amount
    # If everything was zero, return 0 from the first present numeric key.
    for key in keys:
        value = data.get(key)
        if value is None or value == "":
            value = lowered.get(str(key).lower())
        if value is None or value == "":
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None
