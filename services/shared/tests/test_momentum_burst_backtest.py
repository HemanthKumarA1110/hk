"""Momentum Burst evaluator still works; catalog code SCALP-AD-005 is removed."""

from trading_shared.backtest.data_loader import BacktestDataLoader
from trading_shared.strategies.scalping_desk.backtest import run_strategy_backtest
from trading_shared.strategies.scalping_desk.engine import enrich_candles
from trading_shared.strategies.scalping_desk.strategies import evaluate_momentum_burst


class _FakeDb:
    pass


def test_momentum_burst_evaluator_runs_without_error():
    """AD-005 catalog entry is gone; keep evaluator callable for offline scripts."""
    loader = BacktestDataLoader(_FakeDb())
    df = loader._generate_demo("NIFTY", "1m", "2026-05-05", "2026-05-20")
    data = enrich_candles(df.reset_index(drop=True))
    assert "volume_proxy" in data.columns

    for i in range(30, min(80, len(data))):
        seg = data.iloc[max(0, i + 1 - 60) : i + 1]
        evaluate_momentum_burst(seg, "1m", {"rows": []}, 25, enriched=True, skip_session=True)


def test_scalp_ad_005_removed_from_catalog_backtest():
    loader = BacktestDataLoader(_FakeDb())
    df = loader._generate_demo("BANKNIFTY", "1m", "2026-05-05", "2026-07-04")
    result = run_strategy_backtest(
        df,
        "1m",
        15,
        100_000,
        strategy_code="SCALP-AD-005",
        instrument_key="banknifty",
    )
    assert result["total_trades"] == 0
    assert "Unknown" in (result.get("message") or "")
