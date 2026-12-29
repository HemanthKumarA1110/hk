# INTRA-ORB-VWAP-ADX Strategy Report

Generated: 2026-09-04

## Executive verdict

**No meaningful edge on Angel One 5m data. Keep live `enabled: false`.**

Baseline A on 9 liquid names (2026-03-08 → 2026-09-04) produced 105 trades, PF **0.26**, expectancy **−₹14.65**, OOS expectancy **−₹19.61**. Tighter packs cut drawdown via fewer trades but did not repair edge. Do not overfit or promote to live.

---

## 1. Strategy identity

| Field | Value |
|---|---|
| Code | `INTRA-ORB-VWAP-ADX` |
| ID | `orb_vwap_adx` |
| Class | `OrbVwapAdxFilter` |
| Label | ORB + VWAP + ADX |
| Family | intraday |
| Live default | **`enabled: false`** (`live_default_enabled: False`) |
| Paper path | None (app has no paper broker) — backtest only until explicitly enabled |

Independent of `INTRA-ORB` / `INTRA-VWAP-ORB` / scalping / swing. Existing strategy defaults were not changed.

---

## 2. Logic summary (defaults)

| Area | Default behavior |
|---|---|
| Opening range | 09:15–09:30 IST (`orb_minutes=15`) |
| Entry windows | Primary 09:30–11:30; secondary 13:30–14:45; midday avoided; force flat 15:15 |
| Direction | Long/short; confirmed close beyond OR H/L |
| Filters | VWAP, EMA20/50 stack, ADX≥20, RVOL≥1.3, ATR% bounds, chase cap `MAX_BREAKOUT_ATR=0.75` |
| Regime | trend_up / trend_down / range / high_vol / low_vol (range & low_vol blocked by default) |
| Candle quality | Body ratio ≥ 0.50; optional wick filters off |
| Entry modes | `HYBRID` (BREAKOUT / RETEST) |
| Score | 0–100 components logged; min **75** |
| Stop | `HYBRID` ATR 1.2× vs structure/OR; risk **0.60%** of capital |
| Target / manage | FIXED_R **2.0**; partial 50% @ 1R; BE @ 1R; ATR trail 1.5× |
| Daily guards | Max loss 2% (R×risk proxy), max 3 consec losses, max 3 trades, 20m cooldown |
| Duplicate SM | One long and one short breakout consumed per day |
| Fail-safe | Missing/stale ATR/EMA/VWAP/ADX/RVOL/OR → **NO TRADE** |
| Look-ahead | Candle-close confirmation; OR from completed OR bars only; next-bar model via existing BT engine |

All knobs live in `intra_orb_vwap_adx_tuning.py` / `merge_intra_orb_vwap_adx_params`.

---

## 3. Implementation map

| Path | Role |
|---|---|
| `.../intraday_desk/strategies/orb_vwap_adx.py` | Strategy |
| `.../intraday_desk/intra_orb_vwap_adx_tuning.py` | Defaults + merge |
| `.../intraday_desk/catalog.py` | Catalog row + `live_default_enabled` |
| `.../intraday_desk/strategies/__init__.py` | `get_strategy` factory |
| `.../intraday_desk/session.py` | Enrich branch (EMA20/50, ADX, OR 09:30) |
| `.../intraday_desk/backtest.py` | Dedicated BT enrich/risk branch |
| `.../intraday_desk/service.py` | Live force-exit time |
| `.../intraday_desk/reject_codes.py` | ADX/RVOL/score/cooldown/etc. |
| `.../intraday_desk/variations.py` | A–H research packs |
| `frontend/.../IntradayStrategyPanel.jsx` | Respect `live_default_enabled` |
| `frontend/.../IntradayAutoTradingPanel.jsx` | Persist defaults correctly |
| `services/shared/tests/test_orb_vwap_adx.py` | Unit tests |
| `scripts/backtest_intra_orb_vwap_adx.py` | Cache/Angel BT runner |

---

## 4. Unit tests

Command: `pytest tests/test_orb_vwap_adx.py tests/test_equity_strategy_catalog.py tests/test_intraday_desk.py tests/test_vwap_orb_trend.py -q`

**Result: 30 passed.**

Covered: catalog disabled default, ORB/VWAP/EMA/ADX enrich, breakout/retest, score, stop/sizing, trail/partial, time filter, daily loss/cooldown, duplicate SM, missing data, look-ahead OR stability, variations pack, BT smoke. Existing ORB/VWAP tests still green.

---

## 5. Backtest (Angel One primary)

| Item | Value |
|---|---|
| Host | `i-0f00fae4968e466e1` / `16.192.115.204` (`trading-bot`) |
| Cache | `/tmp/intra_vwap_orb_frames.pkl` (`angel_one_enriched_n=9`) |
| Window | 2026-03-08 → 2026-09-04 |
| Symbols | 9 |
| Split | IS 0–60% / OOS 60–100% by bar index |
| Capital | ₹100,000 equal-split across symbols |
| Costs | Existing equity MIS model (brokerage + slippage + STT + fees) |

### Variation table (full sample)

| Var | Trades | WR% | PF | Expectancy | Net PnL | MaxDD% | OOS Exp | OOS PnL |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A_baseline | 105 | 39.05 | 0.26 | -14.65 | -1538.43 | 3.87 | -19.61 | -843.23 |
| B_confirmed_breakout | 75 | 37.33 | 0.27 | -16.04 | -1202.98 | 3.54 | -18.26 | -566.16 |
| C_trend_filter | 46 | 36.96 | 0.26 | -16.92 | -778.34 | 2.58 | -17.01 | -425.35 |
| D_dynamic_stop | 47 | 38.30 | 0.18 | -15.79 | -741.91 | 2.26 | -14.80 | -370.07 |
| E_vol_filter | 26 | 42.31 | 0.24 | -15.14 | -393.68 | 1.11 | -11.00 | -120.99 |
| F_profit_taking | 26 | 42.31 | 0.23 | -15.25 | -396.60 | 1.11 | -11.74 | -129.17 |
| G_trail_variant | 21 | 42.86 | 0.24 | -15.29 | -321.11 | 1.09 | -15.06 | -120.51 |
| H_full_optimized | 29 | 37.93 | 0.20 | -18.16 | -526.74 | 1.52 | -19.89 | -198.89 |

Raw JSON: `docs/INTRA_ORB_VWAP_ADX_BT_SUMMARY.json`.

### Sensitivity / regime notes

- Tightening ADX/RVOL/score (C–H) reduces trade count and DD but expectancy stays deeply negative.
- Best OOS expectancy among packs is still negative (`E_vol_filter` ≈ −11).
- No pack reaches PF ≥ 1.0.
- `meaningful_edge = false`.

### Edge decision

| Question | Answer |
|---|---|
| Robust IS edge? | No |
| Robust OOS edge? | No |
| Promote any pack to live defaults? | **No** |
| Live enable? | **No — keep disabled** |

---

## 6. Validation checklist

| Check | Status |
|---|---|
| No look-ahead in OR/indicators | Pass (unit + design) |
| Candle-close confirmation | Pass |
| Missing data → no trade | Pass |
| Existing INTRA-ORB / VWAP defaults untouched | Pass |
| Live default enabled=false | Pass (catalog + desk defaults + UI) |
| Deploy without Redis wipe | Pass (docker cp + strategy-engine restart only) |
| Open positions at deploy | None on primary scalping desks |

---

## 7. Deploy status

| Stack | Instance | Public IP | Patch | Catalog `INTRA-ORB-VWAP-ADX` |
|---|---|---|---|---|
| `trading-bot` | `i-0f00fae4968e466e1` | 16.192.115.204 | Applied; strategy-engine restarted | `enabled: false` |
| `trading-bot-b` | `i-01d8c1275df00db30` | 13.61.224.53 | Applied; strategy-engine restarted | `enabled: false` |

Patch artifact: `s3://trading-bot-deploy-839325698652-eu-north-1/patches/intra-adx-patch.tgz`  
Redis volumes preserved; no mid-session wipe. Frontend checkbox defaults follow `live_default_enabled` for new codes.

---

## 8. Recommendation

1. Leave `INTRA-ORB-VWAP-ADX` **disabled** in production.
2. Use for research / offline BT only.
3. Do not chase H or other packs for live — they do not create edge.
4. Optional later: richer Angel universe + walk-forward when rate limits allow; still require PF≳1 and positive OOS expectancy before any enable discussion.
