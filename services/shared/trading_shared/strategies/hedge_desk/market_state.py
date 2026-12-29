"""Read the existing Redis chain and stored candles. Does not open a new market socket."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pandas as pd

from trading_shared.market.redis_bus import MarketRedisBus
from trading_shared.market.scrip_master import ScripMasterService
from trading_shared.models.market import MarketCandle
from trading_shared.strategies.hedge_desk.constants import INSTRUMENTS
from trading_shared.strategies.hedge_desk.regime import features_from_frame


def load_market(db, redis_client, instrument_key: str) -> dict[str, Any]:
    meta = INSTRUMENTS[instrument_key]
    bus = MarketRedisBus.__new__(MarketRedisBus)
    bus.client = redis_client
    chain = bus.get_option_chain(meta["underlying"]) or {"underlying": meta["underlying"], "rows": []}
    scrip = ScripMasterService(redis_client)
    inst = None
    try:
        inst = scrip.index_token(meta["underlying"])
    except Exception:
        inst = None
    spot = float(chain.get("spot") or 0)
    if inst is not None:
        tick = bus.get_tick(1, inst.token)
        if tick and float(tick.get("ltp") or 0) > 0:
            spot = float(tick["ltp"])
    chain["spot"] = spot
    chain["underlying"] = meta["underlying"]
    try:
        futures = scrip.futures_chain(meta["underlying"], count=1)
    except Exception:
        futures = []
    if futures:
        fut = futures[0]
        fut_tick = bus.get_tick(2, fut.token)
        chain["future"] = {
            "symbol": fut.symbol,
            "token": fut.token,
            "lot_size": fut.lot_size,
            "ltp": float((fut_tick or {}).get("ltp") or spot or 0),
        }
        if not chain.get("lot_size"):
            chain["lot_size"] = fut.lot_size
    features: dict[str, Any] = {}
    stale = True
    stream = bus.get_stream_status() or {}
    last = stream.get("last_tick_at")
    if stream.get("connected") and last:
        try:
            ts = datetime.fromisoformat(str(last).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            stale = (datetime.now(timezone.utc) - ts).total_seconds() > 15
        except ValueError:
            stale = True
    if db is not None and inst is not None:
        interval = "1m"
        rows = (
            db.query(MarketCandle)
            .filter(MarketCandle.token == inst.token, MarketCandle.interval == interval)
            .order_by(MarketCandle.candle_ts.desc())
            .limit(80)
            .all()
        )
        if len(rows) >= 20:
            frame = pd.DataFrame(
                [
                    {"open": r.open, "high": r.high, "low": r.low, "close": r.close, "volume": r.volume or 0}
                    for r in reversed(rows)
                ]
            )
            features = features_from_frame(frame, vix=chain.get("vix"))
    return {"chain": chain, "features": features, "stale": stale}
