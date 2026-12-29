# INTRA-ORB / INTRA-VWAP-ORB Before vs After

Generated: 2026-09-04 10:26 UTC

## Verdict (Angel walk-forward on AWS primary)

**Keep live defaults at `A_baseline` for both strategies. Do not promote H (or any pack).**

- **INTRA-ORB:** thin sample (6–29 trades). Least-bad pack is `E_vol_filter` (still negative OOS expectancy). `G` worsens PnL/DD; `H` produces **0 trades**.
- **INTRA-VWAP-ORB:** adequate sample (~420–666 trades). All packs lose money (PF ~0.3–0.4). `B_confirmed_breakout` is the best OOS candidate by a small margin vs A, but expectancy remains deeply negative — not enough to change live defaults.
- **Fragile:** VWAP packs D–H flag `pnl_up_expectancy_flat` (less negative PnL / lower DD mainly via fewer trades, without fixing edge).

### Data source (honest)

- Host: `i-0f00fae4968e466e1 / 16.192.115.204 (trading-strategy-engine)`
- Requested: `2026-03-08 -> 2026-09-04 (180d request)`
- Used: Angel One 5m, **9 symbols**, **5189 bars** each, **2026-05-29 → 2026-09-04**
- Split: `IS 0-60% / OOS 60-100% by bar index`
- Capital: ₹100,000
- Note: Universe load attempted 50 Nifty names for 180d. Angel rate limits caused 39 DB fallbacks (~2 trading days). Comparison uses 9 Angel series only (>=1000 bars, ~2026-05-29 to 2026-09-04). Enrichment retry of prior OFAT liquid names also fell back to sparse DB.

---

## INTRA-ORB comparison (A–H)

| Var | Trades | WR% | PF | Expectancy | Net PnL | MaxDD% | Avg R | MaxCL | L/S | OOS Exp | OOS DD | Flags |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---|
| `A_baseline` | 7 | 14.29 | 0.24 | -21.82 | -152.76 | 0.2 | -0.43 | 6 | 7/0 | -34.52 | 0.14 | - |
| `B_confirmed_breakout` | 7 | 14.29 | 0.24 | -21.82 | -152.76 | 0.2 | -0.43 | 6 | 7/0 | -34.52 | 0.14 | - |
| `C_trend_filter` | 7 | 14.29 | 0.24 | -21.82 | -152.76 | 0.2 | -0.43 | 6 | 7/0 | -34.52 | 0.14 | - |
| `D_dynamic_stop` | 7 | 28.57 | 0.66 | -9.08 | -63.55 | 0.13 | 0.14 | 3 | 7/0 | -14.4 | 0.11 | - |
| `E_vol_filter` | 6 | 33.33 | 0.85 | -3.46 | -20.79 | 0.09 | 0.33 | 2 | 6/0 | -4.95 | 0.07 | - |
| `F_profit_taking` | 6 | 50.0 | 0.41 | -9.78 | -58.7 | 0.1 | 0.04 | 2 | 6/0 | -23.11 | 0.07 | - |
| `G_trail_variant` | 29 | 17.24 | 0.09 | -18.93 | -548.93 | 0.55 | -0.34 | 9 | 29/0 | -15.15 | 0.11 | - |
| `H_full_optimized` | 0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0 | 0/0 | 0.0 | 0.0 | thin_sample |

- Best candidate (script score): `E_vol_filter`
- Recommend changing live defaults: **False**

## INTRA-VWAP-ORB comparison (A–H)

| Var | Trades | WR% | PF | Expectancy | Net PnL | MaxDD% | Avg R | MaxCL | L/S | OOS Exp | OOS DD | Flags |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---|
| `A_baseline` | 666 | 48.35 | 0.39 | -12.2 | -8124.26 | 8.28 | 0.27 | 9 | 278/388 | -13.23 | 3.38 | - |
| `B_confirmed_breakout` | 634 | 48.11 | 0.4 | -11.91 | -7548.95 | 7.66 | 0.26 | 12 | 266/368 | -11.47 | 2.8 | - |
| `C_trend_filter` | 614 | 47.72 | 0.4 | -12.08 | -7417.61 | 7.54 | 0.25 | 11 | 252/362 | -11.56 | 2.69 | - |
| `D_dynamic_stop` | 608 | 46.05 | 0.36 | -12.29 | -7470.24 | 7.49 | 0.24 | 11 | 247/361 | -13.91 | 3.11 | pnl_up_expectancy_flat |
| `E_vol_filter` | 448 | 44.2 | 0.33 | -12.83 | -5749.19 | 5.77 | 0.23 | 13 | 175/273 | -13.66 | 2.37 | pnl_up_expectancy_flat |
| `F_profit_taking` | 448 | 44.2 | 0.33 | -12.83 | -5749.19 | 5.77 | 0.23 | 13 | 175/273 | -13.66 | 2.37 | pnl_up_expectancy_flat |
| `G_trail_variant` | 443 | 42.44 | 0.31 | -13.57 | -6012.02 | 6.03 | 0.2 | 13 | 170/273 | -14.35 | 2.47 | pnl_up_expectancy_flat |
| `H_full_optimized` | 421 | 41.57 | 0.34 | -12.88 | -5421.5 | 5.51 | 0.26 | 14 | 165/256 | -13.43 | 2.2 | pnl_up_expectancy_flat |

- Best candidate (script score): `B_confirmed_breakout`
- Recommend changing live defaults: **False**

---

## Recommendation

| Strategy | Worth considering for live? | Why |
|---|---|---|
| INTRA-ORB | **No — keep A** | Sample too thin; every pack has negative expectancy; H is empty |
| INTRA-VWAP-ORB | **No — keep A** | B slightly better OOS vs A but still PF≪1 / negative expectancy; not a promotion case |
| Pack H | **No** | ORB: zero trades; VWAP: fragile PnL/DD improvement without edge repair |

Optional research-only follow-ups (not live): tighter VWAP confirmed-breakout (`B`) or vol filter (`E`) in paper mode after a fuller Angel universe reload when rate limits allow.

---

## Phase 0 — Exact logic verified in code (defaults unchanged)

### INTRA-ORB (`OpeningRangeBreakout`)

| Area | Behavior |
|------|----------|
| Session | OR 09:15–09:55; entry 09:55–10:30; force exit 15:00 IST |
| Entry | Long only; completed 5m close; `prev_close_inside` first-breakout mode |
| Buffer | `breakout_buffer_pct=0.15` |
| Trend | Close > open; close > EMA34; slope off by default |
| Stop | `FIXED_PERCENT` 0.20%; target 3R |
| Cap | 1 trade/day |

### INTRA-VWAP-ORB (`VwapOrbTrendFilter`)

| Area | Behavior |
|------|----------|
| Session | OR → 09:30; entry 09:30–14:00; force exit 15:15 |
| Entry | Long+short; OR + VWAP + EMA5/13 |
| Stop | Tighter of ATR×1.5 and OR edge |
| Exits | BE @ 1.5 ATR; 50% scale @ 1R; EMA5 trail |
| Cap | 1 trade/day; chop disable after 1 consecutive stop |

## Implementation note

Variation packs B–H remain config-only. Live defaults stay `A_baseline`. Re-run:

```bash
STRATEGY=BOTH QUICK=0 python /app/scripts/compare_intra_variations.py
```

Machine-readable: `docs/INTRA_ORB_VWAP_VARIATION_REPORT.json`
