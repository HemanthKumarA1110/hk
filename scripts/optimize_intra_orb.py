#!/usr/bin/env python3
"""OFAT + walk-forward for INTRA-ORB (A_baseline = INTRA_ORB_DEFAULTS).

Loads ~1y Nifty 50 equity 5m via chunked Angel One (persist cache), tunes on
train, selects on validation, reports OOS without using it for search.

Anti-overfit:
  - Walk-forward 60/20/20 by bar index
  - Small grids around known knobs (not huge brute force)
  - Prefer expectancy / PF / controlled DD / OOS consistency over max IS PnL
  - Flag fragile peaks; do not auto-promote live defaults

    BACKTEST_DAYS=365 BACKTEST_USER_ID=1 FORCE_RELOAD=1 \\
      PYTHONUNBUFFERED=1 python /tmp/optimize_intra_orb.py
"""

from __future__ import annotations

import asyncio
import json
import os
import pickle
import sys
import time
from copy import deepcopy
from datetime import date, timedelta
from typing import Any

STRATEGY_CODE = "INTRA-ORB"
MIN_TRADES = int(os.environ.get("MIN_TRADES", "8"))
TOP_N = int(os.environ.get("BACKTEST_TOP_N", "0"))
CAPITAL = float(os.environ.get("BACKTEST_CAPITAL", "100000"))
CACHE = os.environ.get("CANDLE_CACHE", "/tmp/intra_orb_frames_1y.pkl")
SYMBOL_LIMIT = int(os.environ.get("SYMBOL_LIMIT", "0"))  # 0 = full Nifty 50
CHUNK_DAYS = int(os.environ.get("CHUNK_DAYS", "5"))
CHUNK_DELAY = float(os.environ.get("CHUNK_DELAY", "0.45"))
QUICK = os.environ.get("QUICK", "0") == "1"


def baseline_params() -> dict[str, Any]:
    """A_baseline — current production defaults (NOT legacy)."""
    from trading_shared.strategies.intraday_desk.intra_orb_tuning import INTRA_ORB_DEFAULTS

    return dict(INTRA_ORB_DEFAULTS)


def _coverage_ok(df, from_date: date, to_date: date) -> bool:
    if df is None or len(df) < 400:
        return False
    try:
        import pandas as pd

        tmin = pd.to_datetime(df["timestamp"].min(), errors="coerce")
        tmax = pd.to_datetime(df["timestamp"].max(), errors="coerce")
        if tmin is None or tmax is None or pd.isna(tmin) or pd.isna(tmax):
            return False
        span = (tmax.date() - tmin.date()).days + 1
        requested = (to_date - from_date).days + 1
        # ~55% calendar span and enough 5m bars (~40/session day * span * 0.55)
        return span >= int(requested * 0.55) and len(df) >= int(requested * 0.55 * 40)
    except Exception:
        return False


async def _fetch_angel_chunked(user_id: int, exchange: str, token: str, from_date: date, to_date: date):
    import pandas as pd
    import redis
    from trading_shared.broker.angel_one.schemas import CandleRequest
    from trading_shared.broker.angel_one.session_manager import AngelOneSessionManager
    from trading_shared.config import get_settings
    from trading_shared.db.session import SessionLocal

    rate_sleep = float(os.environ.get("RATE_LIMIT_SLEEP", "70"))
    max_retries = int(os.environ.get("CHUNK_RETRIES", "6"))
    settings = get_settings()
    db = SessionLocal()
    frames = []
    try:
        redis_client = redis.from_url(settings.REDIS_URL, decode_responses=True)
        manager = AngelOneSessionManager(db, redis_client)
        client = await manager.get_client_for_user(user_id)
        cur = from_date
        while cur <= to_date:
            chunk_end = min(cur + timedelta(days=CHUNK_DAYS - 1), to_date)
            rows = []
            last_err = None
            for attempt in range(max_retries):
                try:
                    response = await client.get_candles(
                        CandleRequest(
                            exchange=exchange,
                            symboltoken=token,
                            interval="FIVE_MINUTE",
                            fromdate=f"{cur.isoformat()} 09:15",
                            todate=f"{chunk_end.isoformat()} 15:30",
                        )
                    )
                    candles = response.get("data") or []
                    for row in candles:
                        if not isinstance(row, (list, tuple)) or len(row) < 6:
                            continue
                        rows.append(
                            {
                                "timestamp": pd.to_datetime(row[0]),
                                "open": float(row[1]),
                                "high": float(row[2]),
                                "low": float(row[3]),
                                "close": float(row[4]),
                                "volume": float(row[5]),
                            }
                        )
                    last_err = None
                    break
                except Exception as exc:
                    last_err = exc
                    msg = str(exc).lower()
                    if "rate limit" in msg or "access denied" in msg or getattr(exc, "status_code", None) in (403, 429):
                        print(
                            f"    rate-limit {cur}→{chunk_end} attempt {attempt + 1}/{max_retries}; sleep {rate_sleep}s",
                            flush=True,
                        )
                        await asyncio.sleep(rate_sleep)
                        continue
                    if attempt < max_retries - 1:
                        await asyncio.sleep(2.0 * (attempt + 1))
                        continue
                    raise
            if last_err and not rows:
                raise last_err
            if rows:
                frames.append(pd.DataFrame(rows))
            cur = chunk_end + timedelta(days=1)
            if cur <= to_date:
                await asyncio.sleep(CHUNK_DELAY)
    finally:
        db.close()
    if not frames:
        return pd.DataFrame()
    merged = pd.concat(frames, ignore_index=True)
    merged["timestamp"] = pd.to_datetime(merged["timestamp"], errors="coerce")
    return (
        merged.dropna(subset=["timestamp"])
        .drop_duplicates(subset=["timestamp"])
        .sort_values("timestamp")
        .reset_index(drop=True)
    )


def load_frames():
    if os.path.isfile(CACHE) and os.environ.get("FORCE_RELOAD") != "1":
        with open(CACHE, "rb") as f:
            payload = pickle.load(f)
        print(
            f"Loaded cache {CACHE}: symbols={len(payload['frames'])} "
            f"{payload.get('from_date')}→{payload.get('to_date')} src={payload.get('source')}",
            flush=True,
        )
        return payload

    from trading_shared.backtest.data_loader import BacktestDataLoader
    from trading_shared.db.session import SessionLocal
    from trading_shared.strategies.intraday_desk.stock_picker import default_universe

    user_id = int(os.environ.get("BACKTEST_USER_ID", "1"))
    days = int(os.environ.get("BACKTEST_DAYS", "365"))
    allow_db_fallback = os.environ.get("ALLOW_DB_FALLBACK", "1") == "1"
    use_db_only = os.environ.get("USE_DB_ONLY", "0") == "1"
    symbol_pause = float(os.environ.get("SYMBOL_PAUSE", "6"))
    persist = os.environ.get("PERSIST_CANDLES", "1") == "1"
    to_date = date.today()
    from_date = to_date - timedelta(days=days)
    symbols = default_universe()
    if SYMBOL_LIMIT > 0:
        symbols = symbols[:SYMBOL_LIMIT]
    if QUICK:
        symbols = symbols[:8]

    db = SessionLocal()
    frames = []
    sources = {}
    actual_mins = []
    actual_maxs = []
    try:
        loader = BacktestDataLoader(db)
        for symbol in symbols:
            try:
                token, resolved = loader.resolve_token(symbol, None)
                db_df = loader._load_from_db(token, "5m", from_date.isoformat(), to_date.isoformat())
                df = db_df
                src = "database"
                if use_db_only:
                    if len(db_df) < 400:
                        print(f"  skip {resolved}: DB only {len(db_df)} bars", flush=True)
                        continue
                elif not _coverage_ok(db_df, from_date, to_date):
                    print(f"  {resolved}: DB sparse ({len(db_df)} bars) → Angel chunked…", flush=True)
                    try:
                        angel_df = asyncio.run(
                            _fetch_angel_chunked(user_id, "NSE", token, from_date, to_date)
                        )
                        if len(angel_df) > len(db_df):
                            df = angel_df
                            src = "angel_one"
                            if persist and len(angel_df) >= 30:
                                try:
                                    n_saved = loader.save_candles(token, resolved, "NSE", "5m", angel_df)
                                    if n_saved:
                                        print(f"    persisted {n_saved} bars", flush=True)
                                except Exception as pe:
                                    print(f"    persist warn: {pe}", flush=True)
                        elif allow_db_fallback and len(db_df) >= 400:
                            df = db_df
                            src = "database_sparse"
                            print(f"  {resolved}: Angel incomplete; using DB {len(db_df)} bars", flush=True)
                        else:
                            print(f"  skip {resolved}: insufficient data", flush=True)
                            continue
                    except Exception as exc:
                        if allow_db_fallback and len(db_df) >= 400:
                            df = db_df
                            src = "database_sparse"
                            print(f"  {resolved}: Angel failed ({exc}); using DB {len(db_df)} bars", flush=True)
                        else:
                            print(f"  skip {resolved}: {exc}", flush=True)
                            continue
                if len(df) >= 200:
                    frames.append((resolved, df))
                    sources[resolved] = src
                    try:
                        import pandas as pd

                        tmin = pd.to_datetime(df["timestamp"].min(), errors="coerce")
                        tmax = pd.to_datetime(df["timestamp"].max(), errors="coerce")
                        if tmin is not None and not pd.isna(tmin):
                            actual_mins.append(tmin.date().isoformat())
                        if tmax is not None and not pd.isna(tmax):
                            actual_maxs.append(tmax.date().isoformat())
                    except Exception:
                        pass
                    print(f"  {resolved}: {len(df)} bars ({src})", flush=True)
                    # Incremental cache so a mid-run kill does not lose loaded frames.
                    try:
                        mid = {
                            "frames": frames,
                            "source": "angel_one" if any(v == "angel_one" for v in sources.values()) else "database",
                            "sources": dict(sources),
                            "from_date": min(actual_mins) if actual_mins else from_date.isoformat(),
                            "to_date": max(actual_maxs) if actual_maxs else to_date.isoformat(),
                            "requested_from": from_date.isoformat(),
                            "requested_to": to_date.isoformat(),
                            "partial": True,
                        }
                        with open(CACHE, "wb") as f:
                            pickle.dump(mid, f)
                    except Exception as pe:
                        print(f"    cache warn: {pe}", flush=True)
                if (not use_db_only) and symbol_pause > 0 and src == "angel_one":
                    time.sleep(symbol_pause)
            except Exception as exc:
                print(f"  skip {symbol}: {exc}", flush=True)
    finally:
        db.close()

    primary = "angel_one" if any(v == "angel_one" for v in sources.values()) else "database"
    payload = {
        "frames": frames,
        "source": primary,
        "sources": sources,
        "from_date": min(actual_mins) if actual_mins else from_date.isoformat(),
        "to_date": max(actual_maxs) if actual_maxs else to_date.isoformat(),
        "requested_from": from_date.isoformat(),
        "requested_to": to_date.isoformat(),
    }
    with open(CACHE, "wb") as f:
        pickle.dump(payload, f)
    print(f"Cached {len(frames)} symbols → {CACHE}", flush=True)
    return payload


def split_frames(frames, start_frac=0.0, end_frac=1.0, min_bars=80):
    out = []
    for sym, df in frames:
        n = len(df)
        a = int(n * start_frac)
        b = int(n * end_frac)
        part = df.iloc[a:b].reset_index(drop=True)
        if len(part) >= min_bars:
            out.append((sym, part))
    return out


def run_universe(frames, params, picks=None, capital=CAPITAL):
    from trading_shared.strategies.intraday_desk.backtest import run_intraday_universe_backtest

    if picks is None:
        picks = [{"symbol": sym, "score": 1.0} for sym, _ in frames]
        if TOP_N > 0:
            picks = picks[:TOP_N]
    return run_intraday_universe_backtest(
        loader=None,
        user_id=1,
        strategy_code=STRATEGY_CODE,
        exchange="NSE",
        interval="5m",
        from_date="",
        to_date="",
        use_demo_data=False,
        initial_capital=capital,
        risk_pct=float(params.get("risk_pct") or 1.0),
        top_n=max(len(picks), 1),
        params=params,
        symbol_frames=frames,
        picks=picks,
    )


def streaks(trades):
    mw = ml = cw = cl = 0
    for t in trades:
        if float(t.get("pnl") or 0) > 0:
            cw += 1
            cl = 0
            mw = max(mw, cw)
        else:
            cl += 1
            cw = 0
            ml = max(ml, cl)
    return mw, ml


def metrics(res):
    trades = res.get("trades") or []
    n = int(res.get("total_trades") or 0)
    pnl = float(res.get("total_pnl") or 0)
    wins = [t for t in trades if float(t.get("pnl") or 0) > 0]
    losses = [t for t in trades if float(t.get("pnl") or 0) <= 0]
    rs = []
    for t in trades:
        entry = float(t.get("entry_price") or 0)
        stop = float(t.get("stoploss") or 0)
        risk = abs(entry - stop)
        if risk <= 0:
            continue
        rs.append(float(t.get("pnl") or 0) / (risk * max(int(t.get("qty") or 1), 1)))
    reasons = {}
    for t in trades:
        reasons[str(t.get("exit_reason") or "unknown")] = reasons.get(str(t.get("exit_reason") or "unknown"), 0) + 1
    mw, ml = streaks(trades)
    import statistics

    return {
        "trades": n,
        "win_rate": float(res.get("win_rate") or 0),
        "profit_factor": float(res.get("profit_factor") or 0),
        "expectancy": round(pnl / n, 2) if n else 0.0,
        "total_pnl": round(pnl, 2),
        "max_drawdown": float(res.get("max_drawdown") or 0),
        "avg_win": round(sum(float(t["pnl"]) for t in wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(float(t["pnl"]) for t in losses) / len(losses), 2) if losses else 0.0,
        "winning_trades": len(wins),
        "losing_trades": len(losses),
        "max_consec_wins": mw,
        "max_consec_losses": ml,
        "avg_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
        "median_r": round(statistics.median(rs), 3) if rs else 0.0,
        "exit_reasons": reasons,
        "costs": float(res.get("total_costs") or 0),
    }


def score(m, ref_n=20):
    """Prefer expectancy / PF / controlled DD over raw PnL."""
    n = m["trades"]
    wr = float(m["win_rate"])
    pf = min(float(m["profit_factor"] or 0), 4.0)
    exp = float(m["expectancy"] or 0)
    pnl = float(m["total_pnl"] or 0)
    dd = float(m["max_drawdown"] or 0)
    avg_r = float(m.get("avg_r") or 0)
    if n < MIN_TRADES:
        return -100.0 + n + wr * 0.05
    if exp <= 0:
        return wr * 0.5 + pf - 25 - min(dd / 2.0, 15)
    trade_sc = max(0.0, min(n / max(ref_n, 1), 2.5)) * 10
    return (
        wr * 1.5
        + pf * 12
        + max(min(exp / 80, 18), -12)
        + trade_sc
        + max(min(pnl / 2500, 10), -10)
        + max(min(avg_r * 8, 10), -5)
        - min(dd / 2.0, 25)
    )


def flag_fragile(base: dict, cand: dict) -> list[str]:
    flags = []
    if cand["trades"] < max(3, int(base["trades"] * 0.35)):
        flags.append("thin_sample")
    if cand["total_pnl"] > base["total_pnl"] + 500 and cand["expectancy"] <= base["expectancy"]:
        flags.append("pnl_up_expectancy_flat")
    if cand["max_drawdown"] > base["max_drawdown"] * 1.4 + 0.05 and cand["total_pnl"] > base["total_pnl"]:
        flags.append("pnl_up_dd_worse")
    if cand["profit_factor"] < 0.9 and cand["total_pnl"] > 0:
        flags.append("pf_below_1")
    if cand["trades"] < MIN_TRADES:
        flags.append("below_min_trades")
    return flags


def promotion_verdict(base_oos: dict, rec_oos: dict | None, fragile: list[str]) -> dict[str, Any]:
    if not rec_oos:
        return {
            "verdict": "keep_A_baseline",
            "change_live_defaults": False,
            "reason": "No recommended pack produced OOS metrics.",
        }
    oos_better_exp = rec_oos["expectancy"] > base_oos["expectancy"] + 5
    oos_pf_ok = rec_oos["profit_factor"] >= max(1.0, base_oos["profit_factor"])
    oos_dd_ok = rec_oos["max_drawdown"] <= base_oos["max_drawdown"] * 1.15 + 0.05
    oos_trades_ok = rec_oos["trades"] >= max(MIN_TRADES, int(base_oos["trades"] * 0.5))
    oos_positive = rec_oos["expectancy"] > 0 and rec_oos["profit_factor"] >= 1.0
    if fragile:
        return {
            "verdict": "keep_A_baseline",
            "change_live_defaults": False,
            "reason": f"Fragile flags: {', '.join(fragile)}",
        }
    if oos_positive and oos_better_exp and oos_pf_ok and oos_dd_ok and oos_trades_ok:
        return {
            "verdict": "promote_recommended",
            "change_live_defaults": True,
            "reason": "OOS expectancy/PF improve vs baseline with controlled DD and adequate sample.",
        }
    if oos_better_exp and oos_dd_ok and not oos_positive:
        return {
            "verdict": "needs_more_data",
            "change_live_defaults": False,
            "reason": "OOS improved vs baseline but expectancy still non-positive — research only.",
        }
    return {
        "verdict": "keep_A_baseline",
        "change_live_defaults": False,
        "reason": "No clear robust OOS edge vs A_baseline.",
    }


def main() -> int:
    t0 = time.time()
    payload = load_frames()
    frames = payload["frames"]
    if not frames:
        print("No frames loaded — connect Angel One and retry.", flush=True)
        return 1

    base = baseline_params()
    print(
        f"=== {STRATEGY_CODE} A_baseline symbols={len(frames)} "
        f"{payload['from_date']}→{payload['to_date']} src={payload.get('source')} ===",
        flush=True,
    )

    from trading_shared.strategies.intraday_desk.backtest import run_intraday_strategy_backtest

    active = []
    for sym, df in frames:
        r = run_intraday_strategy_backtest(df, STRATEGY_CODE, sym, params=base)
        if int(r.get("total_trades") or 0) > 0:
            active.append((sym, df))
    use_frames = active if len(active) >= 5 else frames
    picks = [{"symbol": sym, "score": 1.0} for sym, _ in use_frames]
    print(f"Active ORB symbols={len(use_frames)} / {len(frames)}", flush=True)
    print("Picks:", [p["symbol"] for p in picks], flush=True)

    print("\n--- BASELINE (A_baseline / INTRA_ORB_DEFAULTS) ---", flush=True)
    base_full = metrics(run_universe(use_frames, base, picks=picks))
    train = split_frames(use_frames, 0.0, 0.6)
    val = split_frames(use_frames, 0.6, 0.8)
    oos = split_frames(use_frames, 0.8, 1.0)
    base_train = metrics(run_universe(train, base, picks=picks))
    base_val = metrics(run_universe(val, base, picks=picks))
    base_oos = metrics(run_universe(oos, base, picks=picks))
    print(
        json.dumps({"full": base_full, "train": base_train, "val": base_val, "oos": base_oos}, indent=2),
        flush=True,
    )

    rows: list[dict] = []
    work = deepcopy(base)
    ref_n = max(base_train["trades"], 8)

    def ev(label, group, params, dataset="train"):
        data = {"train": train, "val": val, "oos": oos, "full": use_frames}[dataset]
        m = metrics(run_universe(data, params, picks=picks))
        sc = score(m, ref_n)
        row = {
            "label": label,
            "group": group,
            "dataset": dataset,
            "params": dict(params),
            "metrics": m,
            "score": round(sc, 2),
        }
        rows.append(row)
        print(
            f"{group:10} {label:28} [{dataset}] n={m['trades']:>3} WR={m['win_rate']:>6}% "
            f"PF={m['profit_factor']:>6} EXP={m['expectancy']:>8} PnL={m['total_pnl']:>9} "
            f"DD={m['max_drawdown']:>6} R={m['avg_r']:>5} sc={sc:>6.1f}",
            flush=True,
        )
        return row

    def best(group):
        g = [r for r in rows if r["group"] == group and r["dataset"] == "train" and r["metrics"]["trades"] >= MIN_TRADES]
        pos = [r for r in g if r["metrics"]["expectancy"] > 0]
        pool = pos or g or [r for r in rows if r["group"] == group and r["dataset"] == "train"]
        if not pool:
            return None
        return max(pool, key=lambda r: (r["score"], r["metrics"]["expectancy"], r["metrics"]["trades"]))

    def lock(group, *keys):
        b = best(group)
        if not b:
            return
        for k in keys:
            if k in b["params"]:
                work[k] = b["params"][k]
        print("LOCK", group, {k: work.get(k) for k in keys}, flush=True)

    # --- Focused OFAT around A_baseline knobs (small grids) ---
    print("\n--- 1 Buffer ---", flush=True)
    for b in ([0.08, 0.10, 0.12, 0.15, 0.18, 0.20] if not QUICK else [0.10, 0.15, 0.20]):
        p = deepcopy(work)
        p["breakout_buffer_pct"] = b
        ev(f"buf_{b}", "buffer", p)
    lock("buffer", "breakout_buffer_pct")

    print("\n--- 2 OR width ---", flush=True)
    for mn, mx in (
        [(0.15, 1.00), (0.20, 1.00), (0.20, 1.20), (0.25, 1.00), (0.25, 1.20), (0.30, 1.20)]
        if not QUICK
        else [(0.20, 1.20), (0.25, 1.00)]
    ):
        p = deepcopy(work)
        p["min_or_width_pct"] = mn
        p["max_or_width_pct"] = mx
        ev(f"w_{mn}_{mx}", "wwidth", p)
    lock("wwidth", "min_or_width_pct", "max_or_width_pct")

    print("\n--- 3 Vol mult ---", flush=True)
    for v in ([1.0, 1.15, 1.3, 1.5, 1.75] if not QUICK else [1.0, 1.3, 1.5]):
        p = deepcopy(work)
        p["vol_mult"] = v
        ev(f"vol_{v}", "vol", p)
    lock("vol", "vol_mult")

    print("\n--- 4 EMA slope ---", flush=True)
    for slope in [False, True]:
        p = deepcopy(work)
        p["ema_slope"] = slope
        p["require_ema34_slope_positive"] = slope
        if slope:
            p["ema_slope_lookback"] = 3
        ev(f"slope_{slope}", "eslope", p)
    lock("eslope", "ema_slope", "require_ema34_slope_positive", "ema_slope_lookback")

    print("\n--- 5 Latest entry ---", flush=True)
    for end in ([10 * 60 + 15, 10 * 60 + 30, 11 * 60, 11 * 60 + 30, 12 * 60] if not QUICK else [10 * 60 + 30, 11 * 60 + 30]):
        p = deepcopy(work)
        p["entry_end_min"] = end
        p["latest_entry_time_min"] = end
        ev(f"end_{end}", "end", p)
    lock("end", "entry_end_min", "latest_entry_time_min")

    print("\n--- 6 Stop mode ---", flush=True)
    for mode, extra in [
        ("FIXED_PERCENT", {"stop_pct": 0.20}),
        ("FIXED_PERCENT", {"stop_pct": 0.30}),
        ("ATR", {"stop_atr_mult": 1.0}),
        ("ATR", {"stop_atr_mult": 1.25}),
        ("OR_STRUCTURE", {}),
    ]:
        if QUICK and mode == "OR_STRUCTURE":
            continue
        p = deepcopy(work)
        p["stop_mode"] = mode
        p.update(extra)
        label = f"stop_{mode}_{extra.get('stop_pct', extra.get('stop_atr_mult', 'struct'))}"
        ev(label, "stopm", p)
    lock("stopm", "stop_mode", "stop_pct", "stop_atr_mult")

    print("\n--- 7 min_rr ---", flush=True)
    for rr in ([2.0, 2.5, 3.0, 3.5] if not QUICK else [2.5, 3.0]):
        p = deepcopy(work)
        p["min_rr"] = rr
        ev(f"rr_{rr}", "target", p)
    lock("target", "min_rr")

    print("\n--- 8 Candle body ---", flush=True)
    for body in ([0.40, 0.50, 0.60, 0.70] if not QUICK else [0.50, 0.60]):
        p = deepcopy(work)
        p["candle_body_min"] = body
        ev(f"body_{body}", "candle", p)
    lock("candle", "candle_body_min")

    # Stability neighbourhood around locked work
    print("\n--- Stability ---", flush=True)
    for db in [-0.03, 0.0, 0.03]:
        p = deepcopy(work)
        p["breakout_buffer_pct"] = max(0.0, float(work["breakout_buffer_pct"]) + db)
        ev(f"stab_buf_{p['breakout_buffer_pct']:.3f}", "stability", p)
    for dv in [-0.15, 0.0, 0.15]:
        p = deepcopy(work)
        p["vol_mult"] = max(1.0, float(work["vol_mult"]) + dv)
        ev(f"stab_vol_{p['vol_mult']:.2f}", "stability", p)

    # Combos: baseline + locked + small perturbations (avoid stacking every OFAT winner blindly)
    print("\n--- Combos / WF ---", flush=True)
    combos = [deepcopy(base), deepcopy(work)]
    for d_buf, d_vol, d_rr in [(-0.03, 0.0, 0.0), (0.0, 0.15, 0.0), (0.0, 0.0, -0.5), (0.03, -0.15, 0.5)]:
        p = deepcopy(work)
        p["breakout_buffer_pct"] = max(0.0, float(p["breakout_buffer_pct"]) + d_buf)
        p["vol_mult"] = max(1.0, float(p["vol_mult"]) + d_vol)
        p["min_rr"] = max(1.5, float(p["min_rr"]) + d_rr)
        combos.append(p)
    seen, unique = set(), []
    for p in combos:
        key = json.dumps(
            {k: p[k] for k in sorted(p) if k in (
                "breakout_buffer_pct", "min_or_width_pct", "max_or_width_pct", "vol_mult",
                "ema_slope", "entry_end_min", "stop_mode", "stop_pct", "stop_atr_mult",
                "min_rr", "candle_body_min",
            )},
            sort_keys=True,
            default=str,
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(p)

    combo_train = [ev(f"combo_{i}", "combo", p) for i, p in enumerate(unique)]
    top = sorted(
        [r for r in combo_train if r["metrics"]["trades"] >= MIN_TRADES and r["metrics"]["expectancy"] > 0],
        key=lambda r: r["score"],
        reverse=True,
    )[:6] or sorted(combo_train, key=lambda r: r["score"], reverse=True)[:4]

    val_rows = []
    for tr in top:
        vr = ev(tr["label"] + "_val", "combo_val", tr["params"], dataset="val")
        val_rows.append({**vr, "train_score": tr["score"]})

    recommended = None
    if val_rows:
        recommended = sorted(
            val_rows,
            key=lambda r: (
                1 if r["metrics"]["expectancy"] > 0 else 0,
                1 if r["metrics"]["profit_factor"] >= 1.0 else 0,
                r["score"],
                r.get("train_score", 0),
            ),
            reverse=True,
        )[0]

    rec_oos = rec_full = None
    fragile: list[str] = []
    if recommended:
        rec_oos = ev("recommended_oos", "oos", recommended["params"], dataset="oos")
        rec_full = ev("recommended_full", "full", recommended["params"], dataset="full")
        fragile = flag_fragile(base_full, rec_full["metrics"] if rec_full else recommended["metrics"])

    verdict = promotion_verdict(base_oos, (rec_oos or {}).get("metrics"), fragile)

    # Slim params for report (diff vs baseline)
    def param_diff(p: dict) -> dict:
        out = {}
        for k, v in p.items():
            if k not in base or base[k] != v:
                out[k] = v
        return out

    eligible = [r for r in rows if r["dataset"] == "train" and r["metrics"]["trades"] >= MIN_TRADES]
    ranked_rows = sorted(eligible, key=lambda r: r["score"], reverse=True)

    def slim_row(r):
        if not r:
            return None
        return {
            "label": r.get("label"),
            "group": r.get("group"),
            "score": r.get("score"),
            "metrics": r.get("metrics"),
            "param_diff": param_diff(r["params"]) if r.get("params") else {},
        }

    report = {
        "strategy": STRATEGY_CODE,
        "baseline_name": "A_baseline",
        "data_source": payload.get("source"),
        "sources": payload.get("sources"),
        "date_range": {
            "from": payload["from_date"],
            "to": payload["to_date"],
            "requested_from": payload.get("requested_from"),
            "requested_to": payload.get("requested_to"),
        },
        "symbols_loaded": len(frames),
        "symbols_active": len(use_frames),
        "picks": [p["symbol"] for p in picks],
        "walk_forward": {"train": "0-60%", "val": "60-80%", "oos": "80-100%"},
        "elapsed_sec": round(time.time() - t0, 1),
        "baseline": {
            "params": base,
            "full": base_full,
            "train": base_train,
            "val": base_val,
            "oos": base_oos,
        },
        "working_params": work,
        "working_param_diff": param_diff(work),
        "top10_train": [slim_row(r) for r in ranked_rows[:10]],
        "recommended": slim_row(recommended) if recommended else None,
        "recommended_params": recommended["params"] if recommended else None,
        "recommended_oos": slim_row(rec_oos) if rec_oos else None,
        "recommended_full": slim_row(rec_full) if rec_full else None,
        "fragile_flags": fragile,
        "promotion": verdict,
        "live_defaults_changed": False,  # script never mutates live defaults
        "notes": [
            "Tuned vs A_baseline (INTRA_ORB_DEFAULTS), not INTRA_ORB_LEGACY.",
            "OFAT on train; combo selection on validation; OOS held out.",
            "Small grids around buffer / OR width / vol / EMA slope / entry / stop / min_rr / body.",
            "Live defaults are NOT auto-changed by this script.",
        ],
    }

    out = os.environ.get("REPORT_PATH", "/tmp/optimize_intra_orb_1y_report.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"\nWrote {out} elapsed={report['elapsed_sec']}s", flush=True)
    print("\n=== TOP 10 TRAIN ===", flush=True)
    for i, r in enumerate(ranked_rows[:10], 1):
        m = r["metrics"]
        print(
            f"{i:2}. [{r['group']}] {r['label']} sc={r['score']} WR={m['win_rate']}% "
            f"PF={m['profit_factor']} EXP={m['expectancy']} tr={m['trades']} PnL={m['total_pnl']}",
            flush=True,
        )
    print("\n=== VERDICT ===", flush=True)
    print(json.dumps(verdict, indent=2), flush=True)
    if recommended:
        print("\n=== RECOMMENDED (param diff vs A_baseline) ===", flush=True)
        print(
            json.dumps(
                {
                    "param_diff": param_diff(recommended["params"]),
                    "val": recommended["metrics"],
                    "oos": (rec_oos or {}).get("metrics"),
                    "full": (rec_full or {}).get("metrics"),
                    "fragile": fragile,
                },
                indent=2,
                default=str,
            ),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
