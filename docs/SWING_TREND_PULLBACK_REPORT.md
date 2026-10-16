# SWING-TREND-PULLBACK — Phase 7 Delivery Report

**Generated:** 4 September 2026  
**Repo:** `trading-bot`  
**Strategy code:** `SWING-TREND-PULLBACK`  
**ID:** `trend_pullback`  
**Display:** Trend Pullback Breakout  
**Live default:** **`enabled: false`** (backtest / research only — no paper broker)

---

## Phase 1 — Inspect (architecture)

Swing desk is modular long-only: catalog → strategy class → `STRATEGY_INSTANCES` → desk config → portfolio BT / live cycle.

| Existing | Code | Live default |
|----------|------|--------------|
| EMA Crossover | `SWING-EMA` | enabled |
| RSI Mean-Reversion | `SWING-RSI` | enabled |
| 20d Breakout + ATR | `SWING-BO-ATR` | enabled |
| *(removed)* | `SWING-PB` | — tests assert absence |

Reuse confirmed: `catalog`, `config`, `regime`, `relative_strength`, `scoring`, `portfolio`, `sizing`, `exits`, `validation`, `backtest`, `stock_picker`, `session`, `guards`, `strategies/base`.

**Weekly bars:** Angel interval map has `ONE_DAY` only — **no `ONE_WEEK`**. HTF uses **daily EMA200 level + slope** as proxy; we never claim weekly was used.

---

## Phase 2 — Design

Independent module (not a restore of SWING-PB):

1. **Trend stack:** EMA20 > EMA50 > EMA200 + rising slopes + HTF proxy (daily EMA200).  
2. **Pullback:** ≤10% from prior impulse peak (past bars only), ATR-normalized, support at EMA20/50 / swing low / prior breakout. Prefer declining PB volume.  
3. **Confirm:** Close breaks prior-day high or consolidation high with strong close + RVOL ≥ 1.2.  
4. **Filters:** RSI soft band 50–75 (reject >80 chase / <40 floor); optional MACD soft score only; ATR% bounds; anti-chase ≤ 2.5 ATR above EMA20; liquidity (avg vol × price); entry score ≥ 75.  
5. **Risk:** ATR/structure stop **1.5×**; desk risk **0.75%**; target **2.5R**; trail chandelier **2.0×** + EMA20/swing; **BE at 1.5R**; soft max hold **20d**; thesis-fail (close < EMA50 / EMA cross).  
6. **Cooldown:** 3 bars after exit (BT + live).  
7. **Desk gates unchanged:** regime / score≥75 / heat / sector / corr / validation.  
8. **Long-only** (CNC swing). Setup phases: IDLE → TREND_OK → PULLBACK → CONFIRM → ENTRY (reject logged).

---

## Phase 3 — Implement (files)

| File | Change |
|------|--------|
| `strategies/swing_desk/strategies/trend_pullback.py` | **NEW** strategy |
| `strategies/swing_desk/strategies/__init__.py` | Register `trend_pullback` |
| `strategies/swing_desk/strategies/base.py` | Optional `cooldown_bars` |
| `strategies/swing_desk/catalog.py` | Catalog row, `live_default_enabled: False` |
| `strategies/swing_desk/config.py` | `enabled: False` + hold 20d — **existing three remain True** |
| `strategies/swing_desk/exits.py` | Optional `breakeven_r` (legacy chandelier unchanged) |
| `strategies/swing_desk/backtest.py` | Cooldown when `strategy.cooldown_bars > 0` |
| `strategies/swing_desk/service.py` | Live cooldown + preferred RS lookback 60d |
| `frontend/.../SwingStrategyPanel.jsx` | Honor `live_default_enabled` |
| `frontend/.../SwingAutoTradingPanel.jsx` | Same for save payload |
| `scripts/run_swing_trend_pullback_backtest.py` | BT harness |
| `tests/test_swing_trend_pullback.py` | Unit coverage |
| `tests/test_swing_desk.py` / `test_equity_strategy_catalog.py` | Catalog/config assertions |

---

## Phase 4 — Tests

```
pytest tests/test_swing_trend_pullback.py tests/test_swing_desk.py tests/test_equity_strategy_catalog.py
→ 35 passed
```

Covered: registration + live disabled, missing data fail-safe, anti-chase/RSI, entry score, ATR stop + 0.75% sizing, BE@1.5R, gap fill at open, no-lookahead peak, cooldown attr, duplicate/in-position, legacy chandelier BE behaviour preserved, existing strategy defaults unchanged.

---

## Phase 5 — Backtest

**Execution model:** signal on bar close → fill next open; gap stops fill at open if gapped through; full delivery cost model.

**Data status:**
- Local Angel/DB universe load: **no sufficient history** (`No symbols with sufficient daily history`).
- SSH to `16.192.115.204:22`: **timed out** (SG likely blocks workstation SSH; SSM used for ops).
- Results below use **synthetic realistic OHLCV** (seed 42, 8 symbols, ~500 bars) to exercise the pipeline — **not a live market edge claim**.

| Metric | Synthetic baseline |
|--------|-------------------|
| Trades | 18 |
| Win rate | 100% *(synthetic artifact)* |
| Total PnL | +₹22,149 |
| Max DD | 0% *(artifact)* |
| Profit factor | inflated by zero losers |
| Next-day execution | true |
| Costs | brokerage/slip/STT/exchange/SEBI/stamp/GST |

**Walk-forward (1 fold on synthetic):** IS 11 trades / OOS 15 trades — both profitable on toy data; **single fold, not multi-year OOS**.

**Sensitivity (RVOL / pullback% / ATR stop):** trade counts stable on this synthetic path; not used for parameter hunting.

**Reject funnel (pre-BT):** rsi_chase, ema_slopes_fail, anti_chase, no_breakout_confirm dominate — strategy is selective by design.

Raw JSON: `docs/SWING_TREND_PULLBACK_BT_RESULTS.json`.

---

## Phase 6 — Validate

| Check | Result |
|-------|--------|
| No look-ahead on peak / indicators | PASS (unit + design) |
| Next-day open fill | PASS (desk BT default) |
| Gap stop → open | PASS (unit) |
| Existing SWING-EMA/RSI/BO-ATR defaults | PASS (still enabled True) |
| Legacy `SWING-PB` absent | PASS |
| Live default disabled | PASS (config + catalog + UI) |
| Fail-safe missing ATR/EMA | PASS → NO TRADE |
| Weekly bars claimed | **NO** — daily EMA200 proxy only |
| Robust real-market edge | **NOT ESTABLISHED** |

---

## Phase 7 — Honest verdict

**Do not enable live.** Synthetic 100% WR / 0% DD is **not** evidence of edge — it reflects friendly generated paths. Angel multi-year Nifty50 history was not available in this run. Objective was robust OOS / controlled DD, not max BT profit; with no trustworthy market sample we report:

> **INCONCLUSIVE / research-only.** Keep `SWING-TREND-PULLBACK` **`enabled: false`**. Re-run `scripts/run_swing_trend_pullback_backtest.py` on Angel history from the EC2 stacks before any go-live discussion. Do not overfit sensitivity knobs to synthetic PnL.

**Confirmation:** App has no paper broker; strategy ships **disabled for live**, backtest-capable only.

---

## Deploy notes

- Code default: `default_strategy_settings()["SWING-TREND-PULLBACK"]["enabled"] = False`.
- Redis merge only overlays known codes; new key appears disabled until an admin explicitly enables it.
- Pre-deploy check (SSM): **no `swing_desk:state:*` keys** on either stack (no open swing desk positions). Redis volumes preserved through compose recreate.
- **Deployed 4 Sep 2026** via `scripts/aws-deploy-both.ps1`:
  - `trading-bot` → `16.192.115.204` (`i-0f00fae4968e466e1`) — verified `OK_LIVE_DISABLED`
  - `trading-bot-b` → `13.61.224.53` (`i-01d8c1275df00db30`) — verified `OK_LIVE_DISABLED`
- Post-deploy assert on both: EMA/RSI/BO-ATR still `enabled: True`; `SWING-TREND-PULLBACK` `enabled: False` + `live_default_enabled: False`.
