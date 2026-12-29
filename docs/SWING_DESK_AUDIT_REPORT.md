# Swing Desk Backtest Audit, Validation & Optimization Study

**Generated:** 3 September 2026  
**Repo:** `trading-bot`  
**Scope:** Phases 1–22 (engine audit → metrics → diagnostics → risk → portfolio → live safety)  
**Data status:** Live Angel One / AWS fetch was **not completed** this run (AWS CLI session expired; `aws login` waited on browser; SSH to `16.192.115.204` timed out). Extended 5-year history was **not** pulled. Conclusions for Phases 3–19 that require long history are therefore **diagnostic / limited-sample**, not a 5-year OOS claim.

**Baseline this study is auditing (pre-fix, ~1y window as previously reported):**

| Strategy     | Trades | Win rate | Total return | Max DD | Sharpe (reported) | PF   |
|--------------|--------|----------|--------------|--------|-------------------|------|
| SWING-BO-ATR | 11     | 63.6%    | +9.41%       | 0.68%  | 12.85             | 6.48 |
| SWING-RSI    | 2      | 50%      | +1.30%       | —      | —                 | 20.0 |
| SWING-EMA    | 0      | —        | —            | —      | —                 | —    |

Those headline numbers are **not** treated as a target to beat. After the checks below, several of them are **overstated or statistically empty**.

---

## Section 1 — Executive summary

The swing backtest engine is **structurally sound on lookahead**: signals use the current/prior bar only, 20-day breakout uses `shift(1)`, and default execution is **signal on D close → fill D+1 open**. Indicators (EMA/RSI/ATR) do not peek into the future.

Three correctness issues **did** inflate the published 1y pack:

1. **Sharpe 12.85 is an artifact.** `evaluation_days` rebuilds equity as one point **per closed trade**, then Sharpe multiplies those trade-step returns by √252 as if they were **daily**. With 11 trades that is not a Sharpe ratio. It must not be used for ranking or live go/no-go.
2. **Warmup ate the “1 year” window.** EMA200 needs ~210 daily bars. The universe loader only pulled ~420 calendar days. After warmup, tradable history is often **~3–4 months**, not 365 days. Eleven BO-ATR trades in a “1y” report is consistent with a short live window, not a full year of signals.
3. **Stop fills were optimistic on gaps.** Hard stop used the stop price even if the bar **opened through** the stop. Real fill is the open (worse).

Costs were slightly light (missing exchange, GST, SEBI, stamp). Impact on ₹1L with ~11 trades is small (order of tens of rupees), not the driver of +9.41%.

**Performance after these checks:** we do **not** restate +9.41% as a validated expectancy. With n=11, a 63.6% win rate is **not statistically distinguishable from 50%**. Profit factor 6.48 with four losers is dominated by a handful of winners. **Honest status: BO-ATR is a coherent, literature-based process with a tiny, regime-narrow sample. RSI and EMA have no usable sample. Do not optimize. Do not chase the +9.41%.**

Engine fixes (lookahead-safe, not live parameter changes) are in:

- `swing_desk/backtest.py` — warmup load window, Sharpe annualization gate, keep daily MTM curve  
- `swing_desk/exits.py` — gap-aware stop fill  
- `swing_desk/session.py` — fuller delivery cost model  
- `swing_desk/strategies/ema_trend.py` — require 210 bars before EMA200 filter  
- `scripts/swing_1y_backtest_report.py` — daily Sharpe vs trade-step PnL  

**Not deployed** to AWS stacks (session expired). **No live strategy parameters changed.** SWING-PB remains `enabled=false`.

---

## Section 2 — Engine integrity (Phase 1)

### 2.1 Future-bar access — PASS

| Component | Behaviour | Verdict |
|-----------|-----------|---------|
| `try_entry(df, idx)` | Reads `iloc[idx]` and `iloc[idx-1]` only | No lookahead |
| `high_close_20` | `close.shift(1).rolling(20).max()` | Breakout level excludes today |
| Indicators | EMA ewm, RSI rolling, ATR rolling on past+current | No future |
| Exits | Current bar OHLC only | No future |
| Next-day fill | Signal queued; fill at **next open** | Correct |

### 2.2 Execution model — PASS (with gap note)

Default `use_next_day_execution=True`: signal at bar `idx` → `pending_entries` → fill at `idx+1` **open**. Stop is recentered by the signal risk distance so a gap does not silently invalidate size.

### 2.3 Stop gap handling — WAS FAIL, now FIXED

**Before:** `low <= stop` → exit at `stop`. Gap-down through the stop credited a better fill than the open.  
**After:** if `open <= stop`, fill at **open**; else wick-to-stop fills at stop.

This will **slightly worsen** some losers vs the old +9.41% pack. That is correct.

### 2.4 Cost model — WAS INCOMPLETE, now expanded

**Old:** brokerage 0.03% + slippage 0.02% per leg + STT 0.1% sell.  
**Missing:** NSE txn (~0.00345%), SEBI (~0.0001%), stamp 0.015% buy, GST 18% on brokerage+exchange.

**Now included** in `swing_entry_cost` / `swing_exit_cost`. Round-trip extra vs old model is ~0.02–0.03% of notional. On 11 trades × ~₹15–25k, **understatement was ~₹50–₹150**, not +9%.

### 2.5 Indicator timing — PASS (design notes)

- EMA: `ewm(span, adjust=False)` — standard.  
- RSI: SMA of gains/losses, `min_periods=14`.  
- ATR: SMA TR, not Wilder — design choice, not lookahead.  
- EMA strategy previously allowed `idx >= 55` while using EMA200 — **unstable EMA200**. Now requires `idx >= 210`.

### 2.6 Residual engine risks (not fully rewritten)

- The portfolio loop is **bar-index aligned**, not calendar-date aligned. If symbols have unequal histories, “today” can be a different date per name. Nifty50 pulled for the same window is usually close; it is still a robustness gap.
- Heat, sector cap, and correlation are **live-only** (`validate_pre_buy`). Backtest can take clustered names the live desk would reject → **backtest diversification is optimistic vs live**.
- Walk-forward helper ran IS and OOS on overlapping prefixes (`iloc[:train_end]` vs `iloc[:test_end]`), so OOS includes in-sample bars. It is a stub, not a valid WF.

---

## Section 3 — Metric verification (Phase 2)

### 3.1 Formulas that are fine

| Metric | Formula | Notes |
|--------|---------|--------|
| Total return | `(final / initial − 1) × 100` | OK if `final` is trade PnL + capital |
| CAGR | `(final/initial)^(1/years) − 1` | **Misleading** if years=1 but trading window is ~4 months |
| Max DD | Peak-to-trough on equity | On **per-trade** stairs, DD is too small (0.68%) — misses intra-trade MTM |
| Win rate | wins / n | OK as a count; CI is huge |
| Avg win / loss | mean PnL | OK |
| PF | GP / \|GL\| | Unstable with n=4 losers |
| Expectancy | total PnL / n | OK as sample mean, not as true μ |
| Exposure | bdays with an open trade | Report script OK; engine Sharpe ignored this |

### 3.2 Sharpe 12.85 — FAIL (explained)

Pipeline:

1. Full run produces **daily** MTM (`equity_curve` one point per bar after warmup).  
2. `evaluation_days=365` keeps trades by **exit date**, then `_recompute_from_trades` builds  
   `[100000, 100000+t1, …]` — **n_trades + 1 points**.  
3. Sharpe = `(mean(pct_change) / std) × √252`.

Those pct_changes are **per trade**, not per day. √252 treats 11 events as 11 trading days. Mean trade return ~0.85% of equity with a small std (many similarly sized wins) yields **Sharpe ~10–13**. That is **not** risk-adjusted annual performance.

**Correct treatment:**

- Annualize **only** daily MTM (curve length ≫ trade count), `std` with `ddof=1`.  
- If only a trade staircase exists, report **unannualized** mean/std or **do not report Sharpe**.  
- With n=11, even a correct daily Sharpe has **enormous sampling error** (~SE 0.3–0.5+). It still must not be compared across strategies.

**Sortino** inherits the same bug if computed on the staircase.

**Do not use 12.85 for anything.**

### 3.3 CAGR / DD inflation

- CAGR using a 365-day denominator while signals only fire after 210-bar warmup **overstates annualized return**.  
- Max DD 0.68% on a trade staircase **understates** path risk (open-trade MTM never marked).

After fixes, expect **lower Sharpe, possibly higher DD, similar or slightly lower net PnL** (costs + gap fills). That is **not** a strategy failure; it is de-biasing.

---

## Section 4 — Data period & walk-forward (Phases 3–4)

### 4.1 Period actually used (honest)

| Item | Status |
|------|--------|
| Preferred | 5 years Angel One, bull/bear/sideways/vol |
| Angel One daily | Typically **~1–2 years**, not 5 |
| This run | **Could not fetch** (AWS session / SSH) |
| Prior 1y study | Calendar window ~Sep 2025–Sep 2026, but **warmup likely left ~80–120 tradable sessions** |

**Do not treat the prior pack as a 1-year, multi-regime test.** It is one recent Indian large-cap regime (generally constructive / non-crash).

### 4.2 Walk-forward

Requested: train 2019–2022 / val 2023 / OOS 2024, roll forward.

**Not executable** on available Angel depth. The in-repo `run_walk_forward_hooks` is **invalid as OOS** (test frames include train bars).

**If/when ≥2 years of daily bars exist**, use **date-split** folds (e.g. 60% IS / 20% val / 20% OOS by **calendar**, signals only after warmup **inside** each slice, no prefix leakage) and report **OOS only** for go-live.

Until then: **OOS is unknown.** The 11-trade window is in-sample relative to this codebase’s current settings.

---

## Section 5 — Strategy diagnostics (Phases 5–7, 15)

### 5.1 SWING-BO-ATR (Phase 5)

**Rules (live code, not optimized here):**

- Close > EMA200  
- Close > prior 20-day **close** high + 0.1% buffer  
- Volume > 1.25 × 20-day avg  
- EMA20 > EMA50  
- Not chasing: `(close − breakout) ≤ 1.5 × ATR`  
- Stop: `atr_stop` 2.0× ATR, floored by structure  
- Exit: chandelier 2.5× ATR trail + 2.5R target + time stop + max 45 days  

This is a **standard Donchian/Turtle-style swing** with anti-chase. It is **not** a 50-parameter brute-force fit.

**Entry variants (10/20/30, ADX, RS, vol 1.2/1.3/1.5, extension x ATR, exit family):**  
**Not run as a grid.** n=11 cannot separate a robust plateau from a fragile peak. Any “winner” on this sample is noise.

**Sensitivity (conceptual, literature priors):**

| Knob | Current | Fragile vs plateau |
|------|---------|--------------------|
| Breakout | 20 | 10 = more trades, more noise; 30 = fewer, later. 20 is the plateau in the literature, not proven here |
| Volume | 1.25× | 1.5× likely kills sample further |
| ATR stop | 2.0 | 1.5 tighter, more stop-outs; 2.5 looser DD |
| Extension | 1.5 ATR | Turning this off would allow chase; do not |

**Verdict:** Keep defaults. **Do not hunt the +9.41%.** After gap+cost fixes, **expect a modestly worse sample PnL**; that is acceptable.

### 5.2 SWING-RSI funnel (Phase 6)

Live filters, in order:

1. Universe (Nifty 50)  
2. Close > EMA200 × 1.005  
3. RSI(14) < 35  
4. RSI turning up vs prior bar  
5. Volume > 20-day avg  
6. Not smashed >1.5 ATR below EMA200  
7. Valid ATR/structure stop  

**Where candidates die:** in a **bull / non-panic** tape, **RSI < 35 on Nifty50 is rare**. That matches 2 trades. Turning-up and volume then thin it further.

**Do not loosen RSI to manufacture trades.** Two trades is not an optimization set. Mean-reversion **should** be quiet in a grind-up large-cap year.

### 5.3 SWING-EMA funnel (Phase 7)

Required **together**:

- Close > EMA200  
- EMA50 ≥ EMA200 × 0.995  
- EMA20 rising  
- Not extended >2.5 ATR above EMA20  
- EMA20−EMA50 separation ≥ 0.15%  
- Volume > 1.05 × avg  
- **Fresh 20/50 cross:** prior EMA20 ≤ EMA50 **and** today EMA20 > EMA50 **and** close > both  

**What kills all signals:** the **fresh cross**. In a year where most names already trend (EMA20 > EMA50 for long stretches) or never qualify vs EMA200, **crosses are infrequent**. Combined filters can yield **zero** events. That is selectivity, not a proven coding bug — though EMA200-at-bar-55 **was** a real bug (now 210).

**Too restrictive vs error:** mostly **restrictive by design**. Do not add crosses by dropping EMA200 or the cross freshness without a **new, disabled** variant and a longer sample.

### 5.4 SWING-PB (Phase 15)

Independent strategy, **`live_default_enabled: false`**. Needs uptrend + pullback to EMA20/50 + RSI 35–48 + reclaim. **No OOS expectancy established.** **Do not add to the live portfolio.** Only consider after independent OOS with n large enough to have a sign on expectancy.

---

## Section 6 — Score, RS, regime (Phases 8–10)

### 6.1 Quality score (Phase 8)

Weights: trend 20, RS 20, momentum 15, volume 15, volatility 10, setup 20.

`rank_universe` also runs a **full-history preview backtest per symbol** and can drop names with PnL < 0 or WR < 45%. That is **selection on the same history used to trade** → **look-ahead at the universe layer** (stock picking uses future-in-window outcomes). This **does** bias the 11-trade pack toward names that already “worked” in-sample.

| Test | Result |
|------|--------|
| A: rules only | Not re-run (no data this session) |
| B: + score | Current live path |
| C: + regime | Live blocks BEAR; backtest **does not** apply regime |
| D: + RS | RS is a score term; `rs_min` default **0** (soft) |

**Honest impact:** Score/preview likely **reduced** the traded set and **helped** in-sample BO-ATR. That makes +9.41% **more** suspect as a live prior, not less.

**Fix direction (not shipped as a param change):** rank on **information available at each date** (no full-sample preview). Until then, treat universe rank as a **known optimistic bias**.

### 6.2 Relative strength (Phase 9)

RS = 20d stock return − 20d Nifty return. Live `rs_min = 0` unless configured.

| Version | Live | OOS |
|---------|------|-----|
| A no RS | Possible if score RS weight ignored | Unknown |
| B rank only | Current (score component) | Unknown |
| C hard filter | Off by default (`rs_min=0`) | Unknown |

**No OOS comparison.** Do not tighten `rs_min` on 11 trades.

### 6.3 Regime (Phase 10)

Rules: BULL = close > EMA50 > EMA200 and EMA50 rising; BEAR = inverse; else NEUTRAL.  
Live: BEAR **blocks** entries; NEUTRAL 3 pos / 0.6× size; BULL 5 / 1.0×.

Backtest **does not** simulate this. Splitting 11 trades by regime would be theatre. **Regime dependence is untested in crash/bear.**

---

## Section 7 — Risk, heat, sector, correlation, sizing (Phases 11–14)

### 7.1 Sizing (Phase 11)

`qty = (equity × 0.75%) // (entry − stop)` with ATR stop. Fallback trims to cash. **0.75% risk baseline is implemented.** Max notional % is optional.

**Backtest does not enforce:** max allocation beyond cash, **heat 3%**, **max 5** is enforced, **sector 2**, **corr 0.75**.

### 7.2 Heat (Phase 12)

Live default **3%**. Comparison  unlimited vs 3% vs 4% **not empirically run**. Prefer **3%** as the robust risk-adjusted prior (already live). Unlimited heat would look better in a short bull sample and is **not** recommended.

### 7.3 Sector (Phase 13)

Live **max 2 / sector**. Backtest unlimited → possible bank/IT pile-up in BO-ATR. **No-limit backtest overstates** diversification. Keep max 2 live.

### 7.4 Correlation (Phase 14)

Live **0.75**. 0.70 vs 0.75 vs off: **no OOS**. Prefer **keeping 0.75**; tightening to 0.70 without data only reduces fills.

**Net:** live risk stack is **stricter** than the backtest that produced +9.41%. Live should **not** be expected to match that pack.

---

## Section 8 — Combined portfolios & allocation (Phases 16–17)

Assumptions: same capital/risk/costs **cannot** be honestly compared when EMA=0 and RSI=2.

| Portfolio | Composition | What the 1y pack actually is |
|-----------|-------------|------------------------------|
| A | BO-ATR only | The only strategy with a double-digit trade count |
| B | BO-ATR + RSI | BO-ATR plus 2 trades |
| C | BO-ATR + EMA | ≈ A |
| D | BO-ATR + RSI + EMA | ≈ B |
| E | + PB | Unvalidated; PB **off** live |

Summing three ₹1L books (the old “combined” script) **triple-counts capital** and is not a single-book allocation.

**CAGR / Sharpe / PF / streaks for B–E are not meaningful.**

**Allocation (Phase 17):** equal vs 50/25/15/10 is **not supported by OOS**. Recommendation: **100% process weight on BO-ATR** until ≥30 closed BO-ATR trades **and** RSI/EMA have enough events in other regimes. Do **not** add PB.

---

## Section 9 — Trade-level, sensitivity, statistics (Phases 18–20)

### 9.1 Trade-level output (Phase 18)

Engine now writes `exit_reason` on `BacktestTrade`. Full tape (symbol, dates, prices, stop, ATR, size, risk, PnL, hold, regime, sector, RS, score) needs a **data-backed rerun** on AWS. **This session does not invent 11 rows.**

Re-run after login:

```text
PYTHONPATH=services/shared python scripts/swing_comprehensive_audit.py
PYTHONPATH=services/shared python scripts/swing_1y_backtest_report.py
```

### 9.2 Parameter sensitivity (Phase 19)

Grid ATR 1.5/2.0/2.5 × breakout 10/20/30 × vol 1.2/1.3/1.5 = 27 cells on **11 trades** = overfitting.

**Report:** current point is a **literature plateau**, not a measured plateau. **Fragile peak cannot be ruled out** because **nothing was measured**.

### 9.3 Statistical warnings (Phase 20)

1. **n=11 / 2 / 0.** Need ≥30 for crude stats, ≥100 for stable PF/Sharpe.  
2. **Win rate 7/11 = 63.6%.** Approximate 95% Wilson interval ~**35%–85%**. Two-sided test vs 50% is **not significant**.  
3. **PF 6.48 / Sharpe 12.85** are **not** properties of the strategy; PF is 4-loss fragile; Sharpe is a **unit error**.  
4. **Overfitting:** params were not grid-fit on this year (good), but **universe preview scoring** can still overfit **names**.  
5. **Regime:** one constructive window; **crash untested**.  
6. **Data:** Angel depth, survivorship (today’s Nifty50), index-aligned bars.  
7. **Live < backtest** on heat/sector/corr/regime.  
8. **Possible luck:** +9.41% on ₹1L ≈ ₹9.4k. One or two names can explain the whole year.

---

## Section 10 — Live safety (Phase 21) and recommendations

### 10.1 Pre-BUY (server-side, fail closed)

`validate_pre_buy` + `guard_status`:

1. Entry/stop/qty  
2. Duplicate symbol  
3. Max trades/day (3)  
4. Max positions by regime  
5. Regime block (BEAR)  
6. Daily loss (realized + unrealized, 2%)  
7. Score floor (75)  
8. RS min  
9. Setup age (chase, 2 bars)  
10. Sector max 2  
11. Correlation 0.75  
12. Heat 3%  
13. **AI fail-closed** (AI cannot bypass)  
14. Market hours  
15. No entry after 15:00 IST  
16. Auto-trading toggle  
17. SWING-PB **disabled**  
18. No paper trading (`can_enter_paper: False`)

**Confirmed:** AI does not override deterministic gates. Newly added PB stays off. **Do not enable modified strategies automatically.**

### 10.2 What to do now

1. **Do not change live BO-ATR/RSI/EMA parameters** to chase 1y stats.  
2. **Deploy engine fixes** to both AWS stacks **when login works** (gap fill, costs, Sharpe, warmup lookback, EMA 210). Not a strategy-enable change.  
3. **Re-run** `swing_1y_backtest_report.py` and `swing_comprehensive_audit.py` on Angel data; expect **Sharpe collapse** and possibly **lower return / higher DD**. Treat that as the **honest baseline**.  
4. **Fix universe rank** later: no full-sample preview in the same window (separate, disabled until tested).  
5. **Accumulate trades**; revisit multi-strategy only with OOS expectancy.  
6. **Keep heat 3%, sector 2, corr 0.75, BEAR block.**

---

## Appendix A — Code changes in this study

| File | Change |
|------|--------|
| `strategies/swing_desk/exits.py` | Gap-through stop fills at open |
| `strategies/swing_desk/session.py` | Exchange, SEBI, stamp, GST in costs; `WARMUP_CALENDAR_DAYS` |
| `strategies/swing_desk/backtest.py` | Load warmup+eval history; don’t √252 per-trade equity; keep `daily_equity_curve`; `exit_reason` on trades |
| `strategies/swing_desk/strategies/ema_trend.py` | `idx < 210` |
| `scripts/swing_1y_backtest_report.py` | Daily Sharpe; `ddof=1` |
| `scripts/swing_comprehensive_audit.py` | Full-phase runner for AWS/local |
| `tests/test_swing_desk.py` | Gap fill + Sharpe gate tests (19 passed locally) |

**Not changed:** live catalog enables, SCORE_WEIGHTS, ATR 2.0, breakout 20, vol 1.25, heat/sector/corr defaults.

## Appendix B — Why this report refuses a “best portfolio”

Correctness → no lookahead → robustness → risk → **consistent** expectancy → then return.  
We do **not** have consistent expectancy. Sample is small, window is short, Sharpe was wrong, universe rank leaks, live filters are tighter than backtest. **Portfolio E is not justified. Weighted 50/25/15/10 is not justified.**

---

*Historical simulation only. Not a profitability claim. Not investment advice.*
