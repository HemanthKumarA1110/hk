"""Final pre-BUY server-side validation checklist (fail closed)."""

from __future__ import annotations

from typing import Any

from trading_shared.strategies.swing_desk.config import (
    DEFAULT_SCORE_MIN,
    daily_loss_limit_inr,
    effective_max_positions,
    regime_allows_entries,
    regime_size_multiplier,
)
from trading_shared.strategies.swing_desk.portfolio import (
    correlation_allows,
    equity_with_unrealized,
    heat_allows,
    sector_allows,
)
from trading_shared.strategies.swing_desk.relative_strength import rs_passes
from trading_shared.strategies.swing_desk.regime import REGIME_NEUTRAL


def validate_pre_buy(
    *,
    symbol: str,
    entry: float,
    stoploss: float,
    qty: int,
    score: float,
    config: dict[str, Any],
    state: dict[str, Any],
    regime: str = REGIME_NEUTRAL,
    rs: float = 0.0,
    setup_age_bars: int = 0,
    symbol_closes=None,
    close_lookup: dict | None = None,
    price_lookup: dict[str, float] | None = None,
    ai_ok: bool = True,
    ai_error: str | None = None,
) -> dict[str, Any]:
    """
    Deterministic gate before any live BUY.
    Returns {"approved": bool, "reasons": [...], "checks": {...}}.
    """
    reasons: list[str] = []
    checks: dict[str, Any] = {}
    positions = list(state.get("active_positions") or [])
    capital = float(config.get("capital") or 100_000)
    price_lookup = price_lookup or {}

    eq_info = equity_with_unrealized(
        capital,
        float(state.get("daily_pnl") or 0),
        positions,
        price_lookup,
    )
    equity = eq_info["equity"]
    checks["equity"] = eq_info

    # 1. Basic price / size
    if entry <= 0 or stoploss <= 0 or stoploss >= entry:
        reasons.append("invalid_entry_or_stop")
    if qty < 1:
        reasons.append("qty_below_1")
    checks["price_size"] = {"entry": entry, "stoploss": stoploss, "qty": qty}

    # 2. Duplicate symbol
    open_symbols = {p.get("symbol") for p in positions}
    if symbol in open_symbols:
        reasons.append("already_open")
    checks["duplicate"] = symbol not in open_symbols

    # 3. Max trades / day
    max_trades = int(config.get("max_trades_per_day") or 3)
    trades_today = int(state.get("trades_today") or 0)
    if trades_today >= max_trades:
        reasons.append("max_trades_reached")
    checks["trades_today"] = {"count": trades_today, "max": max_trades}

    # 4. Dynamic max positions by regime
    max_pos = effective_max_positions(config, regime)
    if len(positions) >= max_pos:
        reasons.append(f"max_positions_regime_{regime}")
    checks["positions"] = {"open": len(positions), "max": max_pos, "regime": regime}

    # 5. Regime allow
    if not regime_allows_entries(config, regime):
        reasons.append(f"regime_{regime}_blocks")
    checks["regime"] = regime

    # 6. Daily loss (realized + unrealized) vs % of equity
    loss_limit = daily_loss_limit_inr(config, equity=capital)
    total_pnl = float(eq_info["total_pnl"])
    if total_pnl <= -loss_limit:
        reasons.append("daily_loss_limit")
    checks["daily_loss"] = {"total_pnl": total_pnl, "limit": -loss_limit}

    # 7. Score floor
    score_min = float(config.get("score_min") or DEFAULT_SCORE_MIN)
    if float(score) < score_min:
        reasons.append(f"score_{score}_below_{score_min}")
    checks["score"] = {"value": score, "min": score_min}

    # 8. Relative strength
    rs_min = float(config.get("rs_min") or 0.0)
    ok_rs, rs_reason = rs_passes({"rs": rs}, rs_min)
    if not ok_rs:
        reasons.append(rs_reason)
    checks["rs"] = {"value": rs, "min": rs_min}

    # 9. Setup freshness / chase protection
    max_age = int(config.get("setup_max_age_bars") or 2)
    if setup_age_bars > max_age:
        reasons.append(f"setup_stale_age_{setup_age_bars}")
    checks["setup_age"] = {"bars": setup_age_bars, "max": max_age}

    # 10. Sector concentration
    ok_sector, sector_reason = sector_allows(
        symbol, positions, int(config.get("sector_max") or 2)
    )
    if not ok_sector:
        reasons.append(sector_reason)
    checks["sector"] = {"ok": ok_sector, "reason": sector_reason or "ok"}

    # 11. Correlation
    if symbol_closes is not None and close_lookup is not None:
        ok_corr, corr_reason, corr_details = correlation_allows(
            symbol,
            symbol_closes,
            positions,
            close_lookup,
            max_corr=float(config.get("corr_max") or 0.75),
            lookback=int(config.get("corr_lookback") or 40),
        )
        if not ok_corr:
            reasons.append(corr_reason)
        checks["correlation"] = {"ok": ok_corr, "details": corr_details, "reason": corr_reason or "ok"}
    else:
        checks["correlation"] = {"ok": True, "skipped": True}

    # 12. Portfolio heat
    proposed_risk = max(entry - stoploss, 0) * qty
    ok_heat, heat_info = heat_allows(
        positions,
        equity,
        proposed_risk,
        max_heat_pct=float(config.get("heat_pct") or 3.0),
    )
    if not ok_heat:
        reasons.append(heat_info.get("reject_reason") or "heat_exceeded")
    checks["heat"] = heat_info

    # 13. AI fail-closed for new entries
    if not ai_ok:
        reasons.append(f"ai_fail_closed:{ai_error or 'ai_error'}")
    checks["ai"] = {"ok": ai_ok, "error": ai_error}
    checks["size_mult"] = regime_size_multiplier(config, regime)

    approved = len(reasons) == 0
    return {
        "approved": approved,
        "reasons": reasons,
        "checks": checks,
        "symbol": symbol,
    }
