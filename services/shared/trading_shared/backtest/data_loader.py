"""Load OHLCV series from the active broker, database cache, or synthetic demo data."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import pandas as pd
from sqlalchemy.orm import Session

from trading_shared.broker.gateway import BrokerGateway
from trading_shared.broker.angel_one.schemas import CandleRequest
from trading_shared.config import get_settings
from trading_shared.market.candle_window import angel_candle_window
from trading_shared.market.scrip_master import ScripMasterService
from trading_shared.models import MarketCandle

logger = logging.getLogger(__name__)

INTERVAL_MAP = {
    "1m": "ONE_MINUTE",
    "3m": "THREE_MINUTE",
    "5m": "FIVE_MINUTE",
    "15m": "FIFTEEN_MINUTE",
    "1d": "ONE_DAY",
}

DEFAULT_PRICES = {
    "NIFTY": 24000.0,
    "BANKNIFTY": 52000.0,
    "SBIN": 800.0,
    "RELIANCE": 2800.0,
}


class BacktestDataLoader:
    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()

    def resolve_token(self, symbol: str, token: str | None = None) -> tuple[str, str]:
        if token:
            return token, symbol
        import redis

        redis_client = redis.from_url(self.settings.REDIS_URL, decode_responses=True)
        scrip = ScripMasterService(redis_client)
        clean = symbol.upper().replace("-EQ", "")
        if clean in ("NIFTY", "BANKNIFTY"):
            inst = scrip.index_token(clean)
            if inst:
                return inst.token, inst.symbol
        for inst in scrip.nifty50_equities():
            if inst.symbol == symbol or inst.symbol.replace("-EQ", "") == clean:
                return inst.token, inst.symbol
        # Prefer scrip-master fallbacks; avoid hard-coding Angel-only index tokens
        if clean == "NIFTY":
            return "26000", symbol
        if clean == "BANKNIFTY":
            return "26009", symbol
        return "1", symbol

    async def load_candles_async(
        self,
        user_id: int,
        symbol: str,
        token: str | None,
        exchange: str,
        interval: str,
        from_date: str,
        to_date: str,
    ) -> tuple[pd.DataFrame, str]:
        """Async candle load for use inside running event loops."""
        token, symbol = self.resolve_token(symbol, token)
        db_df = self._load_from_db(token, interval, from_date, to_date)
        if len(db_df) >= 30:
            return db_df, "database"

        try:
            broker_df, broker_id = await self._load_from_broker_async(
                user_id, exchange, token, symbol, interval, from_date, to_date
            )
            if len(broker_df) >= 30:
                return broker_df, broker_id
        except Exception:
            logger.exception("Broker historical fetch failed for %s", symbol)

        return self._generate_demo(symbol, interval, from_date, to_date), "demo"

    async def _load_from_broker_async(
        self,
        user_id: int,
        exchange: str,
        token: str,
        symbol: str,
        interval: str,
        from_date: str,
        to_date: str,
    ) -> tuple[pd.DataFrame, str]:
        import redis

        redis_client = redis.from_url(self.settings.REDIS_URL, decode_responses=True)
        gateway = BrokerGateway(self.db, redis_client)
        broker_id = gateway.get_active_broker(user_id)
        client = await gateway.get_client_for_user(user_id)
        window = angel_candle_window(from_date, to_date)
        if window is None:
            return pd.DataFrame(), broker_id
        from_str, to_str = window
        response = await client.get_candles(
            CandleRequest(
                exchange=exchange,
                symboltoken=token,
                interval=INTERVAL_MAP.get(interval, "FIVE_MINUTE"),
                fromdate=from_str,
                todate=to_str,
            ),
            tradingsymbol=symbol,
        )
        return self._rows_to_frame(response.get("data") or []), broker_id

    def load(
        self,
        user_id: int,
        symbol: str,
        token: str | None,
        exchange: str,
        interval: str,
        from_date: str,
        to_date: str,
        use_demo_data: bool = False,
    ) -> tuple[pd.DataFrame, str]:
        token, symbol = self.resolve_token(symbol, token)
        if use_demo_data:
            return self._generate_demo(symbol, interval, from_date, to_date), "demo"

        db_df = self._load_from_db(token, interval, from_date, to_date)
        if len(db_df) >= 30:
            return db_df, "database"

        try:
            broker_df, broker_id = self._load_from_broker(
                user_id, exchange, token, symbol, interval, from_date, to_date
            )
            if len(broker_df) >= 30:
                return broker_df, broker_id
        except Exception:
            logger.exception("Broker historical fetch failed for %s", symbol)

        return self._generate_demo(symbol, interval, from_date, to_date), "demo"

    def _load_from_db(self, token: str, interval: str, from_date: str, to_date: str) -> pd.DataFrame:
        start = datetime.fromisoformat(from_date)
        end = datetime.fromisoformat(to_date) + timedelta(days=1)
        rows = (
            self.db.query(MarketCandle)
            .filter(
                MarketCandle.token == token,
                MarketCandle.interval == interval,
                MarketCandle.candle_ts >= start,
                MarketCandle.candle_ts <= end,
            )
            .order_by(MarketCandle.candle_ts.asc())
            .all()
        )
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(
            [
                {
                    "timestamp": r.candle_ts,
                    "open": r.open,
                    "high": r.high,
                    "low": r.low,
                    "close": r.close,
                    "volume": r.volume,
                }
                for r in rows
            ]
        )
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
        return df.dropna(subset=["timestamp"]).drop_duplicates(subset=["timestamp"]).sort_values(
            "timestamp"
        ).reset_index(drop=True)

    def save_candles(
        self,
        token: str,
        symbol: str,
        exchange: str,
        interval: str,
        df: pd.DataFrame,
    ) -> int:
        """Persist fetched candles so later backtests can reuse them."""
        if df is None or df.empty:
            return 0
        work = df.copy()
        work["timestamp"] = pd.to_datetime(work["timestamp"], errors="coerce", utc=True)
        work = work.dropna(subset=["timestamp"])
        if work.empty:
            return 0
        start = work["timestamp"].min().to_pydatetime()
        end = work["timestamp"].max().to_pydatetime()
        existing = {
            row[0]
            for row in self.db.query(MarketCandle.candle_ts)
            .filter(
                MarketCandle.token == token,
                MarketCandle.interval == interval,
                MarketCandle.candle_ts >= start,
                MarketCandle.candle_ts <= end,
            )
            .all()
        }
        added = 0
        for row in work.itertuples(index=False):
            ts = row.timestamp.to_pydatetime() if hasattr(row.timestamp, "to_pydatetime") else row.timestamp
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts in existing:
                continue
            self.db.add(
                MarketCandle(
                    token=token,
                    symbol=symbol,
                    exchange=exchange,
                    interval=interval,
                    candle_ts=ts,
                    open=float(row.open),
                    high=float(row.high),
                    low=float(row.low),
                    close=float(row.close),
                    volume=float(row.volume),
                )
            )
            existing.add(ts)
            added += 1
        if not added:
            return 0
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            logger.exception("Failed to persist %s %s candles for token=%s", interval, symbol, token)
            return 0
        return added

    def _load_from_broker(
        self,
        user_id: int,
        exchange: str,
        token: str,
        symbol: str,
        interval: str,
        from_date: str,
        to_date: str,
    ) -> tuple[pd.DataFrame, str]:
        import redis

        redis_client = redis.from_url(self.settings.REDIS_URL, decode_responses=True)
        gateway = BrokerGateway(self.db, redis_client)

        async def fetch() -> tuple[dict, str]:
            broker_id = gateway.get_active_broker(user_id)
            client = await gateway.get_client_for_user(user_id)
            window = angel_candle_window(from_date, to_date)
            if window is None:
                return {"data": []}, broker_id
            from_str, to_str = window
            response = await client.get_candles(
                CandleRequest(
                    exchange=exchange,
                    symboltoken=token,
                    interval=INTERVAL_MAP.get(interval, "FIVE_MINUTE"),
                    fromdate=from_str,
                    todate=to_str,
                ),
                tradingsymbol=symbol,
            )
            return response, broker_id

        response, broker_id = asyncio.run(fetch())
        return self._rows_to_frame(response.get("data") or []), broker_id

    # Backward-compatible alias
    def _load_from_angel(self, *args, **kwargs):
        return self._load_from_broker(*args, **kwargs)[0]

    @staticmethod
    def _rows_to_frame(candles: list) -> pd.DataFrame:
        records = []
        for row in candles:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            records.append(
                {
                    "timestamp": pd.to_datetime(row[0]),
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[5]),
                }
            )
        return pd.DataFrame(records)

    def _generate_demo(self, symbol: str, interval: str, from_date: str, to_date: str) -> pd.DataFrame:
        start = datetime.fromisoformat(from_date)
        end = datetime.fromisoformat(to_date)
        step = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "1d": 1440}.get(interval, 5)
        if interval == "1d":
            timestamps = pd.date_range(start=start, end=end, freq="B")
        else:
            timestamps = []
            current = start.replace(hour=9, minute=15)
            end_dt = end.replace(hour=15, minute=30)
            while current <= end_dt:
                if current.weekday() < 5 and 9 <= current.hour < 16:
                    timestamps.append(current)
                current += timedelta(minutes=step)

        clean = symbol.upper().replace("-EQ", "").split("-")[0]
        price = DEFAULT_PRICES.get(clean, 1000.0)
        rows = []
        for i, ts in enumerate(timestamps):
            drift = 1 + ((i % 11) - 5) * 0.0015
            close = max(price * drift, 1)
            spike = i % 47 == 0 or i % 83 == 0
            range_mult = 0.008 if spike else 0.002
            high = close * (1 + range_mult)
            low = close * (1 - range_mult)
            open_px = close * (0.9995 if not spike else 0.996)
            rows.append(
                {
                    "timestamp": ts,
                    "open": round(open_px, 2),
                    "high": round(high, 2),
                    "low": round(low, 2),
                    "close": round(close, 2),
                    "volume": 10000 + (i % 5000),
                }
            )
            price = close
        return pd.DataFrame(rows)
