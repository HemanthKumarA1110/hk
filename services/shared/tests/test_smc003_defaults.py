"""SCALP-SMC-003 promoted Nifty defaults."""

from trading_shared.strategies.scalping_desk.smc_orb_fvg_tuning import (
    SMC_ORB_FVG_NIFTY_DEFAULTS,
    SMC_ORB_FVG_NIFTY_LEGACY,
    merge_smc_orb_fvg_params,
)


def test_smc003_promoted_or_band_and_pad():
    d = SMC_ORB_FVG_NIFTY_DEFAULTS
    assert d["smc_orb_range_min"] == 45.0
    assert d["smc_orb_range_max"] == 90.0
    assert d["smc_orb_skip_wide_or"] is True
    assert d["smc_orb_pad_pct"] == 0.003


def test_smc003_legacy_pre_v30():
    leg = SMC_ORB_FVG_NIFTY_LEGACY
    assert leg["smc_orb_range_min"] == 40.0
    assert leg["smc_orb_pad_pct"] == 0.002
    assert leg["smc_orb_skip_wide_or"] is False


def test_merge_nifty_defaults():
    merged = merge_smc_orb_fvg_params(None, "nifty50")
    assert merged["smc_orb_range_max"] == 90.0
    assert merged["smc_orb_pad_pct"] == 0.003
