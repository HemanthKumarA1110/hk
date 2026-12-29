#!/usr/bin/env python3
"""Compare INTRA-ORB / INTRA-VWAP-ORB variation packs A–H side-by-side.

Uses cached frames when available (same caches as optimize_intra_*.py), otherwise
loads from DB. Prefers expectancy / drawdown / PF consistency over max PnL.

    PYTHONUNBUFFERED=1 python scripts/compare_intra_variations.py
    STRATEGY=INTRA-ORB QUICK=1 python scripts/compare_intra_variations.py
"""

from __future__ import annotations

import json
import os
import pickle
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "shared"))

STRATEGY = os.environ.get("STRATEGY", "BOTH")  # INTRA-ORB | INTRA-VWAP-ORB | INTRA-ORB-VWAP-ADX | BOTH | ALL
CAPITAL = float(os.environ.get("BACKTEST_CAPITAL", "100000"))
QUICK = os.environ.get("QUICK", "0") == "1"
CACHE_ORB = os.environ.get("CANDLE_CACHE_ORB", "/tmp/intra_orb_frames.pkl")
CACHE_VWAP = os.environ.get("CANDLE_CACHE_VWAP", "/tmp/intra_vwap_orb_frames.pkl")
CACHE_ADX = os.environ.get("CANDLE_CACHE_ADX", "/tmp/intra_orb_vwap_adx_frames.pkl")
OUT_DIR = Path(os.environ.get("REPORT_DIR", str(ROOT / "docs")))


def load_cache(path: str):
    if os.path.isfile(path):
        with open(path, "rb") as f:
            return pickle.load(f)
    return None


def load_frames_from_db(days: int = 60):
    from trading_shared.backtest.data_loader import BacktestDataLoader
    from trading_shared.db.session import SessionLocal
    from trading_shared.strategies.intraday_desk.stock_picker import default_universe

    user_id = int(os.environ.get("BACKTEST_USER_ID", "1"))
    to_date = date.today()
    from_date = to_date - timedelta(days=days)
    db = SessionLocal()
    frames = []
    try:
        loader = BacktestDataLoader(db)
        symbols = default_universe()
        if QUICK:
            symbols = symbols[:8]
        for symbol in symbols:
            try:
                token, resolved = loader.resolve_token(symbol, None)
                df, src = loader.load(
                    user_id=user_id,
                    symbol=resolved,
                    token=token,
                    exchange="NSE",
                    interval="5m",
                    from_date=from_date.isoformat(),
                    to_date=to_date.isoformat(),
                    use_demo_data=False,
                )
                if len(df) >= 30:
                    frames.append((resolved, df))
                    print(f"  {resolved}: {len(df)} bars ({src})", flush=True)
            except Exception as exc:
                print(f"  skip {symbol}: {exc}", flush=True)
    finally:
        db.close()
    return {
        "frames": frames,
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "source": "database",
    }


def split_frames(frames, start_frac=0.0, end_frac=1.0):
    out = []
    for sym, df in frames:
        n = len(df)
        a = int(n * start_frac)
        b = int(n * end_frac)
        part = df.iloc[a:b].reset_index(drop=True)
        if len(part) >= 30:
            out.append((sym, part))
    return out


def summarize(res: dict) -> dict[str, Any]:
    return {
        "trades": int(res.get("total_trades") or 0),
        "wins": int(res.get("winning_trades") or 0),
        "losses": int(res.get("losing_trades") or 0),
        "win_rate": float(res.get("win_rate") or 0),
        "net_pnl": float(res.get("total_pnl") or 0),
        "gross_pnl": float(res.get("gross_pnl") or 0),
        "costs": float(res.get("total_costs") or 0),
        "profit_factor": float(res.get("profit_factor") or 0),
        "expectancy": float(res.get("expectancy") or 0),
        "avg_trade": float(res.get("avg_trade_pnl") or 0),
        "avg_winner": float(res.get("avg_winner") or 0),
        "avg_loser": float(res.get("avg_loser") or 0),
        "max_dd": float(res.get("max_drawdown") or 0),
        "max_cw": int(res.get("max_consec_wins") or 0),
        "max_cl": int(res.get("max_consec_losses") or 0),
        "avg_r": float(res.get("avg_r") or 0),
        "median_r": float(res.get("median_r") or 0),
        "largest_win": float(res.get("largest_winner") or 0),
        "largest_loss": float(res.get("largest_loser") or 0),
        "trades_per_month": float(res.get("trades_per_month") or 0),
        "long": int(res.get("long_trades") or 0),
        "short": int(res.get("short_trades") or 0),
        "cagr_pct": res.get("cagr_pct"),
    }


def run_universe(frames, strategy_code: str, params: dict):
    from trading_shared.strategies.intraday_desk.backtest import run_intraday_universe_backtest

    picks = [{"symbol": sym, "score": 1.0} for sym, _ in frames]
    if QUICK:
        picks = picks[:5]
        frames = [(s, d) for s, d in frames if s in {p["symbol"] for p in picks}]
    return run_intraday_universe_backtest(
        loader=None,
        user_id=1,
        strategy_code=strategy_code,
        exchange="NSE",
        interval="5m",
        from_date="",
        to_date="",
        use_demo_data=False,
        initial_capital=CAPITAL,
        risk_pct=float(params.get("risk_pct") or 1.0),
        top_n=max(len(picks), 1),
        params=params,
        symbol_frames=frames,
        picks=picks,
    )


def score_row(m: dict, baseline_n: int) -> float:
    """Prefer robust expectancy / PF / DD over raw PnL."""
    n = m["trades"]
    if n < 3:
        return -50 + n
    exp = m["expectancy"]
    pf = min(m["profit_factor"], 3.0)
    dd = m["max_dd"]
    wr = m["win_rate"]
    pnl = m["net_pnl"]
    trade_sc = min(n / max(baseline_n, 1), 2.0) * 8
    if exp <= 0:
        return wr * 0.3 + pf - 20 - dd * 0.2
    return exp * 0.15 + pf * 10 + trade_sc + min(pnl / 2000, 8) - min(dd / 2.0, 20) + wr * 0.2


def flag_fragile(base: dict, cand: dict) -> list[str]:
    flags = []
    if cand["trades"] < max(3, int(base["trades"] * 0.35)):
        flags.append("thin_sample")
    if cand["net_pnl"] > base["net_pnl"] + 500 and cand["expectancy"] <= base["expectancy"]:
        flags.append("pnl_up_expectancy_flat")
    if cand["max_dd"] > base["max_dd"] * 1.4 and cand["net_pnl"] > base["net_pnl"]:
        flags.append("pnl_up_dd_worse")
    if cand["profit_factor"] < 0.9 and cand["net_pnl"] > 0:
        flags.append("pf_below_1")
    return flags


def compare_strategy(strategy_code: str, frames: list, meta: dict) -> dict:
    from trading_shared.strategies.intraday_desk.variations import VARIATION_LABELS, variations_for

    packs = variations_for(strategy_code)
    if QUICK:
        packs = {k: packs[k] for k in list(packs)[:4]}

    train = split_frames(frames, 0.0, 0.6)
    oos = split_frames(frames, 0.6, 1.0)
    rows = []
    print(f"\n=== {strategy_code} symbols={len(frames)} {meta.get('from_date')}→{meta.get('to_date')} ===", flush=True)

    for key, params in packs.items():
        print(f"  running {key}...", flush=True)
        full = summarize(run_universe(frames, strategy_code, params))
        is_m = summarize(run_universe(train, strategy_code, params)) if train else full
        oos_m = summarize(run_universe(oos, strategy_code, params)) if oos else full
        rows.append(
            {
                "variation": key,
                "label": VARIATION_LABELS.get(key, key),
                "params": params,
                "full": full,
                "in_sample": is_m,
                "oos": oos_m,
            }
        )
        print(
            f"    {key:22} full n={full['trades']:>3} WR={full['win_rate']:>5}% "
            f"PF={full['profit_factor']:>5} EXP={full['expectancy']:>8} PnL={full['net_pnl']:>9} "
            f"DD={full['max_dd']:>5} | OOS EXP={oos_m['expectancy']:>8} PnL={oos_m['net_pnl']:>9}",
            flush=True,
        )

    baseline = next((r for r in rows if r["variation"] == "A_baseline"), rows[0])
    base_n = max(baseline["full"]["trades"], 5)
    for row in rows:
        row["score_full"] = round(score_row(row["full"], base_n), 2)
        row["score_oos"] = round(score_row(row["oos"], max(baseline["oos"]["trades"], 3)), 2)
        row["fragile_flags"] = flag_fragile(baseline["full"], row["full"])

    # Prefer OOS score for recommendation when trades exist
    ranked = sorted(rows, key=lambda r: (r["score_oos"], r["score_full"]), reverse=True)
    best = ranked[0]
    recommend_live = best["variation"] == "A_baseline" or (
        best["oos"]["expectancy"] > baseline["oos"]["expectancy"]
        and best["oos"]["max_dd"] <= baseline["oos"]["max_dd"] * 1.15
        and not best["fragile_flags"]
    )
    return {
        "strategy_code": strategy_code,
        "meta": meta,
        "baseline": baseline["variation"],
        "rows": rows,
        "best_candidate": best["variation"],
        "recommend_change_defaults": bool(
            recommend_live and best["variation"] != "A_baseline" and best["oos"]["expectancy"] > 0
        ),
        "note": (
            "Keep live defaults at A_baseline unless recommend_change_defaults is true "
            "and OOS expectancy/DD improve without fragile flags."
        ),
    }


def write_markdown(report: dict, path: Path) -> None:
    lines = [
        "# Intraday ORB / VWAP-ORB Variation Comparison",
        "",
        f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "Objective: robust expectancy and controlled drawdown — not max backtest profit.",
        "Live defaults remain **A_baseline** unless explicitly promoted after OOS review.",
        "",
    ]
    for block in report.get("strategies") or []:
        lines.append(f"## {block['strategy_code']}")
        lines.append("")
        meta = block.get("meta") or {}
        lines.append(f"- Window: {meta.get('from_date')} → {meta.get('to_date')} ({meta.get('source')})")
        lines.append(f"- Best candidate: `{block.get('best_candidate')}`")
        lines.append(f"- Recommend changing live defaults: **{block.get('recommend_change_defaults')}**")
        lines.append("")
        lines.append(
            "| Var | Trades | WR% | PF | Expectancy | Net PnL | MaxDD | OOS Exp | Flags |"
        )
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---|")
        for row in block.get("rows") or []:
            f = row["full"]
            o = row["oos"]
            flags = ",".join(row.get("fragile_flags") or []) or "-"
            lines.append(
                f"| {row['variation']} | {f['trades']} | {f['win_rate']} | {f['profit_factor']} | "
                f"{f['expectancy']} | {f['net_pnl']} | {f['max_dd']} | {o['expectancy']} | {flags} |"
            )
        lines.append("")
        base = next((r for r in block["rows"] if r["variation"] == "A_baseline"), None)
        best = next((r for r in block["rows"] if r["variation"] == block["best_candidate"]), None)
        if base and best:
            lines.append("### Baseline vs best candidate (full sample)")
            lines.append("")
            lines.append("| Metric | Baseline A | Candidate | Delta |")
            lines.append("|---|---:|---:|---:|")
            for key, label in [
                ("trades", "Trades"),
                ("win_rate", "Win rate %"),
                ("profit_factor", "Profit factor"),
                ("expectancy", "Expectancy"),
                ("net_pnl", "Net PnL"),
                ("max_dd", "Max DD %"),
                ("avg_r", "Avg R"),
                ("costs", "Costs"),
            ]:
                b = base["full"][key]
                c = best["full"][key]
                try:
                    delta = round(float(c) - float(b), 2)
                except Exception:
                    delta = "-"
                lines.append(f"| {label} | {b} | {c} | {delta} |")
            lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    t0 = time.time()
    strategies = []
    if STRATEGY in ("INTRA-ORB", "BOTH", "ALL"):
        strategies.append("INTRA-ORB")
    if STRATEGY in ("INTRA-VWAP-ORB", "BOTH", "ALL"):
        strategies.append("INTRA-VWAP-ORB")
    if STRATEGY in ("INTRA-ORB-VWAP-ADX", "ALL"):
        strategies.append("INTRA-ORB-VWAP-ADX")

    cache_map = {
        "INTRA-ORB": CACHE_ORB,
        "INTRA-VWAP-ORB": CACHE_VWAP,
        "INTRA-ORB-VWAP-ADX": CACHE_ADX,
    }

    out = {"strategies": [], "elapsed_sec": 0}
    for code in strategies:
        cache_path = cache_map.get(code, CACHE_ADX)
        payload = load_cache(cache_path)
        # Reuse VWAP/ORB Angel caches when ADX-specific cache is absent.
        if (not payload or not payload.get("frames")) and code == "INTRA-ORB-VWAP-ADX":
            for alt in (CACHE_VWAP, CACHE_ORB):
                payload = load_cache(alt)
                if payload and payload.get("frames"):
                    print(f"Using shared cache {alt} for {code}", flush=True)
                    break
        if not payload or not payload.get("frames"):
            print(f"No cache at {cache_path}; loading DB...", flush=True)
            try:
                payload = load_frames_from_db(days=int(os.environ.get("BACKTEST_DAYS", "60")))
            except Exception as exc:
                print(f"DB load failed for {code}: {exc}", flush=True)
                continue
        frames = payload["frames"]
        if QUICK:
            frames = frames[:6]
        if not frames:
            print(f"No frames for {code}", flush=True)
            continue
        block = compare_strategy(
            code,
            frames,
            {
                "from_date": payload.get("from_date"),
                "to_date": payload.get("to_date"),
                "source": payload.get("source", "cache"),
                "symbols": len(frames),
            },
        )
        out["strategies"].append(block)

    out["elapsed_sec"] = round(time.time() - t0, 1)
    suffix = "ADX" if strategies == ["INTRA-ORB-VWAP-ADX"] else "ORB_VWAP"
    json_path = OUT_DIR / (
        "INTRA_ORB_VWAP_ADX_VARIATION_REPORT.json"
        if suffix == "ADX"
        else "INTRA_ORB_VWAP_VARIATION_REPORT.json"
    )
    md_path = OUT_DIR / (
        "INTRA_ORB_VWAP_ADX_VARIATION.md" if suffix == "ADX" else "INTRA_ORB_VWAP_BEFORE_AFTER.md"
    )
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    write_markdown(out, md_path)
    print(f"\nWrote {json_path}", flush=True)
    print(f"Wrote {md_path}", flush=True)
    print(f"Elapsed {out['elapsed_sec']}s", flush=True)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
