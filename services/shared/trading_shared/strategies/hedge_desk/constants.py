"""Hedge-desk defaults. Numeric caps cannot be raised above the mandatory limits."""

from __future__ import annotations

REGIME_STRONG_BULLISH = "STRONG_BULLISH"
REGIME_STRONG_BEARISH = "STRONG_BEARISH"
REGIME_SIDEWAYS = "SIDEWAYS"
REGIME_TIGHT_RANGE = "TIGHT_RANGE"
REGIME_VOL_EXPANSION = "VOLATILITY_EXPANSION"
REGIME_VOL_CONTRACTION = "VOLATILITY_CONTRACTION"
REGIME_UNCERTAIN = "UNCERTAIN"

REGIMES = (
    REGIME_STRONG_BULLISH,
    REGIME_STRONG_BEARISH,
    REGIME_SIDEWAYS,
    REGIME_TIGHT_RANGE,
    REGIME_VOL_EXPANSION,
    REGIME_VOL_CONTRACTION,
    REGIME_UNCERTAIN,
)

HEDGE_01 = "HEDGE-01"
HEDGE_02 = "HEDGE-02"
HEDGE_03 = "HEDGE-03"
HEDGE_04 = "HEDGE-04"
HEDGE_05 = "HEDGE-05"
HEDGE_06 = "HEDGE-06"

STRATEGY_NAMES = {
    HEDGE_01: "Bull Call Spread",
    HEDGE_02: "Bear Put Spread",
    HEDGE_03: "Iron Condor",
    HEDGE_04: "Iron Butterfly",
    HEDGE_05: "Long Straddle",
    HEDGE_06: "Futures + Protective Option",
}

REGIME_STRATEGIES = {
    REGIME_STRONG_BULLISH: (HEDGE_01, HEDGE_06),
    REGIME_STRONG_BEARISH: (HEDGE_02, HEDGE_06),
    REGIME_SIDEWAYS: (HEDGE_03,),
    REGIME_TIGHT_RANGE: (HEDGE_04,),
    REGIME_VOL_EXPANSION: (HEDGE_05,),
    REGIME_VOL_CONTRACTION: (),
    REGIME_UNCERTAIN: (),
}

MANDATORY_MAX_RISK_PCT = 0.5
MANDATORY_MAX_DAILY_LOSS_PCT = 1.5
MANDATORY_MAX_OPEN = 2

INSTRUMENTS = {
    "nifty50": {"underlying": "NIFTY", "label": "Nifty 50"},
    "banknifty": {"underlying": "BANKNIFTY", "label": "Bank Nifty"},
}


def default_config() -> dict:
    return {
        "auto_enabled": False,
        "profile": "intraday",
        "enabled_strategies": {code: True for code in STRATEGY_NAMES},
        "virtual_capital": 100_000.0,
        "risk_per_strategy_pct": MANDATORY_MAX_RISK_PCT,
        "max_daily_loss_pct": MANDATORY_MAX_DAILY_LOSS_PCT,
        "max_open_strategies": MANDATORY_MAX_OPEN,
        "naked_selling": False,
        "expiry_entries": False,
        "long_delta_min": 0.50,
        "long_delta_max": 0.65,
        "short_delta_min": 0.20,
        "short_delta_max": 0.30,
        "condor_delta_min": 0.15,
        "condor_delta_max": 0.20,
        "protect_delta_min": 0.25,
        "protect_delta_max": 0.40,
        "max_spread_pct": 2.5,
        "min_oi": 1000,
        "min_volume": 50,
        "min_premium": 1.0,
        "slippage_pct": 0.05,
        "brokerage_per_order": 20.0,
        "charge_pct": 0.05,
        "target_r_multiple": 1.5,
        "stop_loss_fraction_of_max_loss": 1.0,
        "trail_arm_r": 1.0,
        "trail_giveback_r": 0.4,
        "scalp_max_entries": 3,
        "intraday_max_entries": 2,
        "scalp_max_hold_minutes": 15,
        "intraday_max_hold_minutes": 240,
        "adx_strong": 22.0,
        "adx_sideways": 18.0,
        "rsi_bull": 55.0,
        "rsi_bear": 45.0,
        "tight_range_atr_pct": 0.15,
        "expansion_atr_ratio": 1.35,
        "risk_free_rate": 0.06,
    }


def clamp_config(raw: dict | None) -> dict:
    cfg = default_config()
    for key, value in (raw or {}).items():
        if key in cfg:
            cfg[key] = value
    cfg["risk_per_strategy_pct"] = min(float(cfg["risk_per_strategy_pct"]), MANDATORY_MAX_RISK_PCT)
    cfg["max_daily_loss_pct"] = min(float(cfg["max_daily_loss_pct"]), MANDATORY_MAX_DAILY_LOSS_PCT)
    cfg["max_open_strategies"] = min(int(cfg["max_open_strategies"]), MANDATORY_MAX_OPEN)
    cfg["naked_selling"] = False
    cfg["expiry_entries"] = False
    cfg["virtual_capital"] = max(float(cfg["virtual_capital"] or 0), 0.0)
    enabled = cfg.get("enabled_strategies") or {}
    cfg["enabled_strategies"] = {code: bool(enabled.get(code, True)) for code in STRATEGY_NAMES}
    cfg["profile"] = "scalping" if str(cfg.get("profile")) == "scalping" else "intraday"
    return cfg
