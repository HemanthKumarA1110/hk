"""Per-user trading mode. Missing key stays live so current behavior is unchanged."""

from __future__ import annotations

import json

import redis

MODE_LIVE = "live"
MODE_PAPER = "paper"
VALID_MODES = {MODE_LIVE, MODE_PAPER}

SCALP_INSTRUMENTS = ("nifty50", "banknifty")


class ModeSwitchError(ValueError):
    """Raised when a mode change would cross an open position."""


class TradingModeStore:
    def __init__(self, redis_url: str):
        self.client = redis.from_url(redis_url, decode_responses=True)

    def _key(self, user_id: int) -> str:
        return f"trading_mode:{user_id}"

    def get(self, user_id: int) -> str:
        raw = self.client.get(self._key(user_id))
        mode = str(raw or MODE_LIVE).strip().lower()
        if mode not in VALID_MODES:
            return MODE_LIVE
        return mode

    def set(self, user_id: int, mode: str) -> str:
        wanted = str(mode or "").strip().lower()
        if wanted not in VALID_MODES:
            raise ModeSwitchError("Mode must be live or paper")
        current = self.get(user_id)
        if wanted == current:
            return current
        blockers = open_position_labels(self.client, user_id, current)
        if blockers:
            raise ModeSwitchError(
                "Close open positions before switching: " + ", ".join(blockers)
            )
        self.client.set(self._key(user_id), wanted)
        return wanted


def live_orders_allowed(redis_url: str, user_id: int) -> bool:
    return TradingModeStore(redis_url).get(user_id) == MODE_LIVE


def _book_has_trades(raw: str | None, *list_keys: str) -> bool:
    if not raw:
        return False
    try:
        state = json.loads(raw)
    except json.JSONDecodeError:
        return False
    for key in list_keys:
        rows = state.get(key) or []
        if isinstance(rows, list) and rows:
            return True
    return False


def open_position_labels(client, user_id: int, mode: str) -> list[str]:
    """Names of books that still have an open position in the active mode."""
    labels: list[str] = []
    for instrument in SCALP_INSTRUMENTS:
        if mode == MODE_PAPER:
            key = f"scalping:desk:{user_id}:{instrument}:paper"
        else:
            key = f"scalping:desk:{user_id}:{instrument}:state"
        if _book_has_trades(client.get(key), "active_trades"):
            labels.append(instrument)
        hedge_key = f"hedge:desk:{user_id}:{instrument}:{mode}"
        if _book_has_trades(client.get(hedge_key), "active"):
            labels.append(f"hedge-{instrument}")
    if mode == MODE_PAPER:
        swing_key = f"swing_desk:state:{user_id}:paper"
        intra_key = f"intraday_desk:state:{user_id}:paper"
    else:
        swing_key = f"swing_desk:state:{user_id}"
        intra_key = f"intraday_desk:state:{user_id}"
    if _book_has_trades(client.get(swing_key), "active_positions", "positions"):
        labels.append("swing")
    if _book_has_trades(client.get(intra_key), "active_positions", "positions"):
        labels.append("intraday")
    return labels
