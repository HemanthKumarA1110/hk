#!/usr/bin/env python3
"""Export Nifty 50 daily open/close + 1-minute bars to Excel.

NSE cash session is 09:15–15:30 IST (not 22:30). By default this script exports
minute bars for the full session. Set MINUTE_END=10:30 for morning-only window.

Usage (inside strategy-engine / backtesting container with Angel connected):

    BACKTEST_USER_ID=1 python scripts/export_nifty50_minute_excel.py

Optional env:
    DAYS=30
    BACKTEST_USER_ID=1
    MINUTE_START=09:15
    MINUTE_END=15:30
    OUT_PATH=/tmp/nifty50_last_month.xlsx
    CHUNK_DAYS=3
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import date, datetime, timedelta, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")


def _parse_hhmm(value: str, default: time) -> time:
    text = (value or "").strip()
    if not text:
        return default
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


async def load_nifty_1m(
    user_id: int,
    start: date,
    end: date,
    *,
    chunk_days: int = 3,
) -> tuple[pd.DataFrame, str]:
    from trading_shared.db.session import SessionLocal
    from trading_shared.backtest.data_loader import BacktestDataLoader

    db = SessionLocal()
    try:
        loader = BacktestDataLoader(db)
        frames: list[pd.DataFrame] = []
        source = "unknown"
        cur = start
        while cur <= end:
            chunk_end = min(cur + timedelta(days=chunk_days - 1), end)
            df, src = await loader.load_candles_async(
                user_id,
                "NIFTY",
                None,
                "NSE",
                "1m",
                cur.isoformat(),
                chunk_end.isoformat(),
            )
            source = src or source
            if df is not None and not df.empty:
                frames.append(df)
                print(
                    f"  chunk {cur} -> {chunk_end}: {len(df)} bars ({src})",
                    flush=True,
                )
            else:
                print(f"  chunk {cur} -> {chunk_end}: empty ({src})", flush=True)
            await asyncio.sleep(1.2)
            cur = chunk_end + timedelta(days=1)
    finally:
        db.close()

    if not frames:
        return pd.DataFrame(), source

    out = pd.concat(frames, ignore_index=False)
    if not isinstance(out.index, pd.DatetimeIndex):
        if "timestamp" in out.columns:
            out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True)
            out = out.set_index("timestamp")
        else:
            raise RuntimeError("Candle frame has no DatetimeIndex or timestamp column")

    if out.index.tz is None:
        out.index = out.index.tz_localize("UTC")
    out = out.sort_index()
    out = out[~out.index.duplicated(keep="last")]
    return out, source


def build_excel(
    bars: pd.DataFrame,
    *,
    minute_start: time,
    minute_end: time,
    out_path: Path,
    data_source: str,
    start: date,
    end: date,
) -> Path:
    ist = bars.copy()
    ist.index = ist.index.tz_convert(IST)

    # Keep NSE cash session window only
    session = ist.between_time(minute_start, minute_end, inclusive="both")
    if session.empty:
        raise RuntimeError(
            f"No bars in window {minute_start.strftime('%H:%M')}–{minute_end.strftime('%H:%M')} IST"
        )

    # Daily open/close from full session day (09:15–15:30) for accuracy
    full_day = ist.between_time(time(9, 15), time(15, 30), inclusive="both")
    if full_day.empty:
        full_day = session

    daily = (
        full_day.groupby(full_day.index.date)
        .agg(
            day_open=("open", "first"),
            day_high=("high", "max"),
            day_low=("low", "min"),
            day_close=("close", "last"),
            bars=("close", "count"),
        )
        .reset_index()
        .rename(columns={"index": "date"})
    )
    daily["date"] = pd.to_datetime(daily["date"]).dt.strftime("%Y-%m-%d")

    minutes = session.reset_index()
    ts_col = minutes.columns[0]
    minutes = minutes.rename(columns={ts_col: "timestamp_ist"})
    minutes["date"] = minutes["timestamp_ist"].dt.strftime("%Y-%m-%d")
    minutes["time_ist"] = minutes["timestamp_ist"].dt.strftime("%H:%M:%S")
    minutes["timestamp_ist"] = minutes["timestamp_ist"].dt.strftime("%Y-%m-%d %H:%M:%S")
    keep = [
        "date",
        "time_ist",
        "timestamp_ist",
        "open",
        "high",
        "low",
        "close",
        "volume",
    ]
    minutes = minutes[[c for c in keep if c in minutes.columns]]

    # Wide sheet: one row per day, columns for each minute close (+ daily open/close)
    pivot = session.copy()
    pivot["date"] = pivot.index.strftime("%Y-%m-%d")
    pivot["time_ist"] = pivot.index.strftime("%H:%M")
    wide_close = pivot.pivot_table(
        index="date", columns="time_ist", values="close", aggfunc="last"
    )
    wide = daily.set_index("date")[["day_open", "day_close"]].join(wide_close, how="left")
    wide = wide.reset_index()

    meta = pd.DataFrame(
        [
            {"field": "symbol", "value": "NIFTY 50 (index)"},
            {"field": "exchange", "value": "NSE"},
            {"field": "interval", "value": "1 minute"},
            {"field": "request_start", "value": start.isoformat()},
            {"field": "request_end", "value": end.isoformat()},
            {"field": "minute_window_ist", "value": f"{minute_start.strftime('%H:%M')}-{minute_end.strftime('%H:%M')}"},
            {"field": "note", "value": "NSE equity cash session is 09:15–15:30 IST; no cash index minutes after 15:30."},
            {"field": "data_source", "value": data_source},
            {"field": "daily_rows", "value": len(daily)},
            {"field": "minute_rows", "value": len(minutes)},
            {"field": "generated_at_ist", "value": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")},
        ]
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(out_path, engine="openpyxl") as writer:
        meta.to_excel(writer, sheet_name="Meta", index=False)
        daily.to_excel(writer, sheet_name="Daily_Open_Close", index=False)
        minutes.to_excel(writer, sheet_name="Minute_Bars", index=False)
        wide.to_excel(writer, sheet_name="Daily_with_Minute_Closes", index=False)
    return out_path


async def main() -> int:
    days = max(1, int(os.getenv("DAYS", "30")))
    user_id = int(os.getenv("BACKTEST_USER_ID", "1"))
    chunk_days = max(1, int(os.getenv("CHUNK_DAYS", "3")))
    minute_start = _parse_hhmm(os.getenv("MINUTE_START", "09:15"), time(9, 15))
    minute_end = _parse_hhmm(os.getenv("MINUTE_END", "15:30"), time(15, 30))
    out_path = Path(os.getenv("OUT_PATH", "/tmp/nifty50_last_month.xlsx"))

    end = datetime.now(IST).date()
    start = end - timedelta(days=days)

    print(f"Fetching NIFTY 1m {start} → {end} (user={user_id}) …", flush=True)
    bars, source = await load_nifty_1m(user_id, start, end, chunk_days=chunk_days)
    if bars.empty:
        print("ERROR: no candle data returned", file=sys.stderr)
        return 1

    path = build_excel(
        bars,
        minute_start=minute_start,
        minute_end=minute_end,
        out_path=out_path,
        data_source=source,
        start=start,
        end=end,
    )
    print(f"Wrote {path} ({path.stat().st_size} bytes) source={source}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
