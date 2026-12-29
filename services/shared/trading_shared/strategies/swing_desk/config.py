"""Centralized swing desk configuration — all risk/selection knobs are configurable."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from trading_shared.strategies.equity_trailing import equity_trailing_defaults
from trading_shared.strategies.scalping_desk.premium_trailing import merge_dynamic_trailing

# ---------------------------------------------------------------------------
# Defaults (initial production baseline — not claimed optimal)
# ---------------------------------------------------------------------------

DEFAULT_CAPITAL = 100_000.0
DEFAULT_RISK_PCT = 0.75  # % of equity risked per new trade
DEFAULT_MAX_TRADES_PER_DAY = 3
DEFAULT_MAX_OPEN_POSITIONS = 5
DEFAULT_HEAT_PCT = 3.0  # max sum of open risk / equity
DEFAULT_DAILY_LOSS_PCT = 2.0  # realized + unrealized vs session equity
DEFAULT_SCORE_MIN = 75.0
DEFAULT_SECTOR_MAX = 2
DEFAULT_CORR_MAX = 0.75
DEFAULT_ATR_STOP_MULT = 2.0
DEFAULT_ATR_PERIOD = 14
DEFAULT_TOP_PICKS = 10
DEFAULT_TARGET_R = 2.5
DEFAULT_SETUP_MAX_AGE_BARS = 2  # chase protection: signal must be fresh
DEFAULT_CORR_LOOKBACK = 40
DEFAULT_RS_LOOKBACK = 20
DEFAULT_RS_MIN = 0.0  # relative strength vs Nifty (pct points over lookback)

# Dynamic max positions by market regime (overridable via config)
DEFAULT_REGIME_MAX_POSITIONS = {
    "BULL": 5,
    "NEUTRAL": 3,
    "BEAR": 1,
}

# Regime blocks / size multipliers for new entries
DEFAULT_REGIME_ALLOW_ENTRIES = {
    "BULL": True,
    "NEUTRAL": True,
    "BEAR": False,
}
DEFAULT_REGIME_SIZE_MULT = {
    "BULL": 1.0,
    "NEUTRAL": 0.6,
    "BEAR": 0.0,
}

# Hold-day defaults by strategy (used if strategy class does not override)
DEFAULT_MAX_HOLD_DAYS = {
    "SWING-EMA": 45,
    "SWING-RSI": 15,
    "SWING-BO-ATR": 45,
}

# Score component weights (sum ~100 when all maxed)
SCORE_WEIGHTS = {
    "trend": 20,
    "relative_strength": 20,
    "momentum": 15,
    "volume": 15,
    "volatility": 10,
    "setup_quality": 20,
}


def default_strategy_settings() -> dict[str, dict[str, bool]]:
    return {
        "SWING-EMA": {"enabled": True},
        "SWING-RSI": {"enabled": True},
        "SWING-BO-ATR": {"enabled": True},
    }


def default_desk_config() -> dict[str, Any]:
    return {
        "auto_trading_enabled": False,
        "strategy_mode": "ai",
        "manual_strategy_code": "SWING-EMA",
        "capital": DEFAULT_CAPITAL,
        "max_trades_per_day": DEFAULT_MAX_TRADES_PER_DAY,
        "max_open_positions": DEFAULT_MAX_OPEN_POSITIONS,
        "risk_pct": DEFAULT_RISK_PCT,
        "heat_pct": DEFAULT_HEAT_PCT,
        "daily_loss_pct": DEFAULT_DAILY_LOSS_PCT,
        # Legacy INR field kept for UI compatibility; derived from daily_loss_pct when unset
        "max_daily_loss_inr": round(DEFAULT_CAPITAL * DEFAULT_DAILY_LOSS_PCT / 100, 2),
        "score_min": DEFAULT_SCORE_MIN,
        "sector_max": DEFAULT_SECTOR_MAX,
        "corr_max": DEFAULT_CORR_MAX,
        "atr_stop_mult": DEFAULT_ATR_STOP_MULT,
        "atr_period": DEFAULT_ATR_PERIOD,
        "top_picks": DEFAULT_TOP_PICKS,
        "target_r": DEFAULT_TARGET_R,
        "setup_max_age_bars": DEFAULT_SETUP_MAX_AGE_BARS,
        "corr_lookback": DEFAULT_CORR_LOOKBACK,
        "rs_lookback": DEFAULT_RS_LOOKBACK,
        "rs_min": DEFAULT_RS_MIN,
        "regime_max_positions": dict(DEFAULT_REGIME_MAX_POSITIONS),
        "regime_allow_entries": dict(DEFAULT_REGIME_ALLOW_ENTRIES),
        "regime_size_mult": dict(DEFAULT_REGIME_SIZE_MULT),
        "use_next_day_execution": True,  # backtest preference
        "swing_strategy_settings": default_strategy_settings(),
        "dynamic_trailing_enabled": False,
        "dynamic_trailing": equity_trailing_defaults(),
    }


# Keys that may be persisted / updated via save_config
CONFIG_KEYS = frozenset(default_desk_config().keys())


def merge_desk_config(raw: dict | None) -> dict[str, Any]:
    """Merge stored Redis config onto defaults (deep for nested dicts)."""
    cfg = default_desk_config()
    if not raw:
        return cfg

    for key, value in raw.items():
        if key not in CONFIG_KEYS and key != "swing_strategy_settings":
            continue
        if key == "swing_strategy_settings" and isinstance(value, dict):
            continue
        if key in ("regime_max_positions", "regime_allow_entries", "regime_size_mult") and isinstance(value, dict):
            base = dict(cfg[key])
            base.update(value)
            cfg[key] = base
        elif key == "dynamic_trailing":
            continue
        elif key == "dynamic_trailing_enabled":
            cfg[key] = bool(value)
        elif value is not None:
            cfg[key] = value

    # Strategy settings: start from defaults, overlay stored (inline to avoid circular import)
    merged_settings = default_strategy_settings()
    raw_settings = (raw or {}).get("swing_strategy_settings") or {}
    for code, settings in raw_settings.items():
        if code in merged_settings and isinstance(settings, dict):
            merged_settings[code] = {**merged_settings[code], **settings}
    cfg["swing_strategy_settings"] = merged_settings
    cfg["dynamic_trailing_enabled"] = bool(cfg.get("dynamic_trailing_enabled"))
    cfg["dynamic_trailing"] = merge_dynamic_trailing(raw)

    # Keep max_daily_loss_inr aligned when only pct is set
    capital = float(cfg.get("capital") or DEFAULT_CAPITAL)
    if raw.get("daily_loss_pct") is not None and raw.get("max_daily_loss_inr") is None:
        cfg["max_daily_loss_inr"] = round(capital * float(cfg["daily_loss_pct"]) / 100, 2)
    elif raw.get("max_daily_loss_inr") is not None and raw.get("daily_loss_pct") is None:
        # Derive pct from INR for equity-based daily stop
        cfg["daily_loss_pct"] = round(float(cfg["max_daily_loss_inr"]) / max(capital, 1) * 100, 4)

    return cfg


def effective_max_positions(config: dict[str, Any], regime: str) -> int:
    base = int(config.get("max_open_positions") or DEFAULT_MAX_OPEN_POSITIONS)
    by_regime = config.get("regime_max_positions") or DEFAULT_REGIME_MAX_POSITIONS
    regime_cap = int(by_regime.get(regime, base) if isinstance(by_regime, dict) else base)
    return max(1, min(base, regime_cap))


def regime_allows_entries(config: dict[str, Any], regime: str) -> bool:
    allow = config.get("regime_allow_entries") or DEFAULT_REGIME_ALLOW_ENTRIES
    if isinstance(allow, dict):
        return bool(allow.get(regime, regime != "BEAR"))
    return regime != "BEAR"


def regime_size_multiplier(config: dict[str, Any], regime: str) -> float:
    mults = config.get("regime_size_mult") or DEFAULT_REGIME_SIZE_MULT
    if isinstance(mults, dict):
        return float(mults.get(regime, 1.0))
    return 1.0


def daily_loss_limit_inr(config: dict[str, Any], equity: float | None = None) -> float:
    """Daily loss ceiling in INR from pct of equity (preferred) or legacy INR."""
    base = float(equity if equity is not None else config.get("capital") or DEFAULT_CAPITAL)
    if config.get("daily_loss_pct") is not None:
        return base * float(config["daily_loss_pct"]) / 100.0
    return float(config.get("max_daily_loss_inr") or DEFAULT_CAPITAL * DEFAULT_DAILY_LOSS_PCT / 100)


def snapshot_config(config: dict[str, Any]) -> dict[str, Any]:
    return deepcopy(config)
