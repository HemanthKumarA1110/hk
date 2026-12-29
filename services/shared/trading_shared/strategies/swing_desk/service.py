"""Swing desk — auto-trading, AI/manual strategy selection, delivery orders."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, datetime, timezone
from typing import Any

import pandas as pd
import redis
from sqlalchemy.orm import Session

from trading_shared.ai.decision_engine import DecisionEngine
from trading_shared.ai.features import FeatureExtractor
from trading_shared.ai.learning import AdaptiveLearner
from trading_shared.ai.regime import RegimeDetector
from trading_shared.config import get_settings
from trading_shared.execution.auto_trading import AutoTradingStore, compute_auto_trade_qty
from trading_shared.execution.executor import OrderExecutor, OrderRejectedError
from trading_shared.execution.paper_engine import PaperTradingEngine
from trading_shared.execution.trading_mode import MODE_PAPER, TradingModeStore
from trading_shared.strategies.equity_trailing import row_atr, row_features, update_equity_trail
from trading_shared.market.redis_bus import MarketRedisBus
from trading_shared.market.scrip_master import ScripMasterService
from trading_shared.risk.manager import RiskManager
from trading_shared.schemas.order import OrderCreateRequest
from trading_shared.strategies.data_provider import StrategyDataProvider
from trading_shared.strategies.swing_desk.config import (
    merge_desk_config,
    regime_size_multiplier,
)
from trading_shared.strategies.swing_desk.guards import guard_status
from trading_shared.strategies.swing_desk.portfolio import (
    equity_with_unrealized,
    portfolio_heat,
    sector_counts,
)
from trading_shared.strategies.swing_desk.regime import REGIME_NEUTRAL, detect_regime
from trading_shared.strategies.swing_desk.scoring import score_candidate
from trading_shared.strategies.swing_desk.session import WARMUP_BARS, enrich_swing_frame, position_qty
from trading_shared.strategies.swing_desk.sizing import volatility_position_qty
from trading_shared.strategies.swing_desk.strategies import get_strategy
from trading_shared.strategies.swing_desk.validation import validate_pre_buy
from trading_shared.strategies.swing_engine import SwingEngine
from trading_shared.strategies.swing_scanner import AngelOneSwingDataProvider

logger = logging.getLogger(__name__)

REDIS_CONFIG_PREFIX = "swing_desk:config"
REDIS_STATE_PREFIX = "swing_desk:state"
REDIS_CYCLE_LOCK_PREFIX = "swing_desk:cycle_lock"
CYCLE_LOCK_TTL_SEC = 55


def default_desk_config() -> dict[str, Any]:
    from trading_shared.strategies.swing_desk.config import default_desk_config as _default

    return _default()


class SwingDeskService:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id
        self.settings = get_settings()
        self.redis = redis.from_url(self.settings.REDIS_URL, decode_responses=True)

    def _config_key(self) -> str:
        return f"{REDIS_CONFIG_PREFIX}:{self.user_id}"

    def _execution_mode(self) -> str:
        mode = TradingModeStore(self.settings.REDIS_URL).get(self.user_id)
        return mode if mode in {"live", MODE_PAPER} else "live"

    def _state_key(self) -> str:
        if self._execution_mode() == MODE_PAPER:
            return f"{REDIS_STATE_PREFIX}:{self.user_id}:paper"
        return f"{REDIS_STATE_PREFIX}:{self.user_id}"

    def _cycle_lock_key(self) -> str:
        return f"{REDIS_CYCLE_LOCK_PREFIX}:{self.user_id}"

    def _paper_blocks_live_orders(self) -> bool:
        return self._execution_mode() == MODE_PAPER

    def get_config(self) -> dict[str, Any]:
        raw = self.redis.get(self._config_key())
        loaded = json.loads(raw) if raw else None
        return merge_desk_config(loaded)

    def save_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        cfg = self.get_config()
        cfg.update({k: v for k, v in updates.items() if v is not None or k == "swing_strategy_settings"})
        cfg = merge_desk_config(cfg)
        self.redis.set(self._config_key(), json.dumps(cfg))
        self._sync_auto_trading_store(cfg)
        return cfg

    def _sync_auto_trading_store(self, cfg: dict[str, Any]) -> None:
        store = AutoTradingStore(self.settings.REDIS_URL)
        capital = float(cfg.get("capital") or 100_000)
        per_trade = capital / max(float(cfg.get("max_open_positions") or 5), 1)
        store.save_config(
            self.user_id,
            {
                "engine": "swing",
                "enabled": bool(cfg.get("auto_trading_enabled")),
                "max_orders_per_day": int(cfg.get("max_trades_per_day") or 3),
                "max_order_amount": round(per_trade, 2),
            },
        )
        loss_pct = float(cfg.get("daily_loss_pct") or 2.0)
        store.save_config(self.user_id, {"max_daily_loss_pct": loss_pct})

    def get_state(self) -> dict[str, Any]:
        raw = self.redis.get(self._state_key())
        today = date.today().isoformat()
        state = {
            "day": today,
            "trades_today": 0,
            "daily_pnl": 0.0,
            "active_positions": [],
            "trade_history": [],
            "last_run_at": None,
            "last_error": None,
            "regime": REGIME_NEUTRAL,
            "regime_detail": {},
            "heat": {},
            "last_candidates": [],
            "last_rejections": [],
            "cycle_id": None,
        }
        if raw:
            loaded = json.loads(raw)
            if loaded.get("day") == today:
                state.update(loaded)
            else:
                # Rollover daily counters; keep multi-day positions
                state["trade_history"] = (loaded.get("trade_history") or [])[-50:]
                state["active_positions"] = loaded.get("active_positions") or []
                state["regime"] = loaded.get("regime") or REGIME_NEUTRAL
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        self.redis.set(self._state_key(), json.dumps(state))

    def _acquire_cycle_lock(self) -> bool:
        return bool(
            self.redis.set(self._cycle_lock_key(), datetime.now(timezone.utc).isoformat(), nx=True, ex=CYCLE_LOCK_TTL_SEC)
        )

    def _release_cycle_lock(self) -> None:
        try:
            self.redis.delete(self._cycle_lock_key())
        except Exception:
            pass

    def toggle_auto_trading(self, enabled: bool) -> dict[str, Any]:
        cfg = self.save_config({"auto_trading_enabled": enabled})
        mode = TradingModeStore(self.settings.REDIS_URL).get(self.user_id)
        return {
            "auto_trading_enabled": enabled,
            "trading_mode": mode,
            "paper_mode": mode == MODE_PAPER,
            "config": cfg,
        }

    def get_desk_payload(self) -> dict[str, Any]:
        cfg = self.get_config()
        state = self.get_state()
        price_lookup = {
            p["symbol"]: float(p.get("mark") or p.get("entry_price") or p.get("entry") or 0)
            for p in (state.get("active_positions") or [])
            if p.get("symbol")
        }
        guards = guard_status(state, cfg, regime=state.get("regime"), price_lookup=price_lookup)
        mode = TradingModeStore(self.settings.REDIS_URL).get(self.user_id)
        heat = portfolio_heat(state.get("active_positions") or [], float(guards.get("equity") or cfg.get("capital") or 100_000))
        return {
            "config": cfg,
            "state": state,
            "guards": guards,
            "trading_mode": mode,
            "paper_mode": mode == MODE_PAPER,
            "regime": state.get("regime_detail") or {"regime": state.get("regime")},
            "heat": heat,
            "sector_exposure": sector_counts(state.get("active_positions") or []),
            "candidates": state.get("last_candidates") or [],
            "rejections": state.get("last_rejections") or [],
        }

    def reconcile_positions_hook(self, broker_positions: list[dict] | None = None) -> dict[str, Any]:
        """
        Startup / soft reconciliation: enrich Redis positions with marks and flag orphans.
        Does not auto-close broker positions.
        """
        state = self.get_state()
        active = list(state.get("active_positions") or [])
        broker_syms = {str(p.get("symbol") or p.get("tradingsymbol") or "") for p in (broker_positions or [])}
        notes: list[str] = []
        for pos in active:
            pos.setdefault("initial_stop", pos.get("stoploss"))
            pos.setdefault("attribution", pos.get("attribution") or {})
            if broker_syms and pos.get("symbol") not in broker_syms:
                notes.append(f"redis_only:{pos.get('symbol')}")
        state["active_positions"] = active
        state["reconcile_notes"] = notes[-20:]
        state["reconciled_at"] = datetime.now(timezone.utc).isoformat()
        self._save_state(state)
        return {"positions": len(active), "notes": notes}

    def _build_ai_engine(self) -> DecisionEngine:
        bus = MarketRedisBus(self.settings.REDIS_URL)
        scrip = ScripMasterService(self.redis)
        data = StrategyDataProvider(bus, scrip)
        learner = AdaptiveLearner(self.db, self.redis)
        return DecisionEngine(
            FeatureExtractor(data, bus),
            RegimeDetector(data),
            learner.get_scorer(),
            enter_threshold=self.settings.AI_DECISION_THRESHOLD,
        )

    def _nifty_proxy_frame(self, provider: AngelOneSwingDataProvider) -> pd.DataFrame | None:
        """Build equal-weight Nifty proxy from loaded Nifty 50 frames (fallback for regime/RS)."""
        frames: list[pd.DataFrame] = []
        for token, symbol in provider.nifty_universe()[:50]:
            df = provider.build_daily_frame(token, symbol, days=260)
            if len(df) >= 60:
                frames.append(df.reset_index(drop=True))
            if len(frames) >= 15:
                break
        if len(frames) < 5:
            return None
        min_len = min(len(f) for f in frames)
        closes = pd.concat([f["close"].iloc[-min_len:].reset_index(drop=True) for f in frames], axis=1)
        proxy = pd.DataFrame(
            {
                "close": closes.mean(axis=1),
                "open": closes.mean(axis=1),
                "high": closes.mean(axis=1) * 1.002,
                "low": closes.mean(axis=1) * 0.998,
                "volume": 1_000_000,
            }
        )
        if "timestamp" in frames[0].columns:
            proxy["timestamp"] = frames[0]["timestamp"].iloc[-min_len:].reset_index(drop=True)
        return proxy

    async def run_auto_cycle(self) -> dict[str, Any]:
        if not self._acquire_cycle_lock():
            return {
                "executed_entries": [],
                "executed_exits": [],
                "skipped": ["cycle_lock_held"],
                "errors": [],
                "idempotent_skip": True,
            }

        try:
            return await self._run_auto_cycle_locked()
        finally:
            self._release_cycle_lock()

    async def _run_auto_cycle_locked(self) -> dict[str, Any]:
        cfg = self.get_config()
        state = self.get_state()
        cycle_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        state["cycle_id"] = cycle_id
        result: dict[str, Any] = {
            "executed_entries": [],
            "executed_exits": [],
            "skipped": [],
            "errors": [],
            "rejections": [],
            "regime": None,
            "cycle_id": cycle_id,
        }

        if not cfg.get("auto_trading_enabled"):
            result["skipped"].append("Auto trading disabled")
            return result

        scrip = ScripMasterService(self.redis)
        provider = AngelOneSwingDataProvider(
            MarketRedisBus(self.settings.REDIS_URL),
            scrip,
            self.db,
            self.user_id,
        )
        nifty_df = self._nifty_proxy_frame(provider)
        regime_info = detect_regime(nifty_df)
        regime = regime_info.get("regime") or REGIME_NEUTRAL
        state["regime"] = regime
        state["regime_detail"] = regime_info
        result["regime"] = regime_info

        # Mark positions for unrealized PnL / heat
        price_lookup: dict[str, float] = {}
        close_lookup: dict[str, pd.Series] = {}
        for pos in state.get("active_positions") or []:
            token = pos.get("token")
            symbol = pos.get("symbol")
            if not token or not symbol:
                continue
            df = provider.build_daily_frame(str(token), symbol, days=260)
            if len(df) < 5:
                continue
            mark = float(df.iloc[-1]["close"])
            pos["mark"] = mark
            price_lookup[symbol] = mark
            close_lookup[symbol] = df["close"].astype(float)
            # days held enrichment
            entry_idx = int(pos.get("entry_idx") or 0)
            pos["days_held"] = max(0, len(df) - 1 - entry_idx) if entry_idx else pos.get("days_held")

        eq_info = equity_with_unrealized(
            float(cfg.get("capital") or 100_000),
            float(state.get("daily_pnl") or 0),
            state.get("active_positions") or [],
            price_lookup,
        )
        state["heat"] = portfolio_heat(state.get("active_positions") or [], eq_info["equity"])
        guards = guard_status(state, cfg, regime=regime, price_lookup=price_lookup)

        await self._process_exits(cfg, state, result, provider)

        if not guards.get("can_enter"):
            result["skipped"].extend(guards.get("alerts") or [])
            state["last_run_at"] = datetime.now(timezone.utc).isoformat()
            state["last_rejections"] = result.get("rejections") or []
            self._save_state(state)
            logger.info(
                "swing_desk_cycle skip_entries user=%s regime=%s alerts=%s",
                self.user_id,
                regime,
                guards.get("alerts"),
            )
            return result

        signals, candidates, frame_cache = self._collect_signals(cfg, provider, nifty_df)
        state["last_candidates"] = candidates[:20]
        if not signals:
            result["skipped"].append("No swing signals")
            state["last_run_at"] = datetime.now(timezone.utc).isoformat()
            self._save_state(state)
            return result

        mode = cfg.get("strategy_mode", "ai")
        ai_engine = None
        if mode == "ai":
            try:
                ai_engine = self._build_ai_engine()
            except Exception as exc:
                logger.exception("Swing AI engine init failed — fail closed")
                result["skipped"].append(f"AI fail-closed: {exc}")
                state["last_run_at"] = datetime.now(timezone.utc).isoformat()
                self._save_state(state)
                return result

        open_symbols = {p["symbol"] for p in state.get("active_positions") or []}
        trading_mode = TradingModeStore(self.settings.REDIS_URL).get(self.user_id)
        risk = RiskManager(self.settings.REDIS_URL)
        size_mult = regime_size_multiplier(cfg, regime)

        for signal in signals:
            symbol = signal.get("symbol")
            if not symbol or symbol in open_symbols:
                continue

            meta = signal.get("metadata") or {}
            score = float(meta.get("quality_score") or 0)
            rs = float(meta.get("rs") or 0)
            setup_age = int(meta.get("setup_age_bars") or 0)
            code = meta.get("strategy_code") or cfg.get("manual_strategy_code") or "SWING-EMA"

            # Strategy cooldown (e.g. SWING-TREND-PULLBACK: 3 sessions after exit)
            try:
                strat = get_strategy(strategy_code=code)
                cd_bars = int(getattr(strat, "cooldown_bars", 0) or 0)
            except ValueError:
                cd_bars = 0
            if cd_bars > 0:
                history = state.get("trade_history") or []
                exits = [
                    t
                    for t in history
                    if t.get("symbol") == symbol and t.get("exit") is not None
                ]
                if exits:
                    last = exits[-1]
                    exit_ts = last.get("exit_time") or last.get("exit_ts") or last.get("entry_time")
                    if exit_ts:
                        try:
                            from datetime import datetime as _dt

                            exited = _dt.fromisoformat(str(exit_ts).replace("Z", "+00:00"))
                            age_days = (datetime.now(timezone.utc) - exited).days
                            if age_days < cd_bars:
                                result["skipped"].append(f"{symbol}: cooldown_{cd_bars}d")
                                result["rejections"].append(
                                    {"symbol": symbol, "reasons": [f"cooldown_{cd_bars}d"]}
                                )
                                logger.info(
                                    "swing_desk_reject user=%s symbol=%s reasons=[cooldown_%sd]",
                                    self.user_id,
                                    symbol,
                                    cd_bars,
                                )
                                continue
                        except (TypeError, ValueError):
                            pass

            ai_ok = True
            ai_error = None
            size_pct = 100.0
            if mode == "ai":
                try:
                    decision = ai_engine.evaluate_signal(signal, has_open_position=False).to_dict()
                    if decision.get("action") not in ("enter", "scale_in"):
                        result["skipped"].append(f"{symbol}: AI rejected ({decision.get('action')})")
                        result["rejections"].append({"symbol": symbol, "reasons": [f"ai_{decision.get('action')}"]})
                        continue
                    size_pct = float(decision.get("recommended_size_pct") or 100)
                except Exception as exc:
                    ai_ok = False
                    ai_error = str(exc)
                    logger.exception("Swing AI evaluate failed for %s — fail closed", symbol)

            side = str(signal.get("side", "BUY")).upper()
            entry = float(signal.get("entry") or 0)
            stoploss = float(signal.get("stoploss") or 0)
            if entry <= 0 or stoploss <= 0:
                continue

            evaluation = risk.evaluate_trade(entry, stoploss, side)
            if not evaluation["approved"]:
                result["skipped"].append(f"{symbol}: {evaluation['reason']}")
                result["rejections"].append({"symbol": symbol, "reasons": [evaluation["reason"]]})
                continue

            equity = float(
                equity_with_unrealized(
                    float(cfg.get("capital") or 100_000),
                    float(state.get("daily_pnl") or 0),
                    state.get("active_positions") or [],
                    price_lookup,
                )["equity"]
            )
            risk_qty = int(evaluation["position_size"]["qty"] or 0)
            qty = volatility_position_qty(
                equity,
                entry,
                stoploss,
                risk_pct=float(cfg.get("risk_pct") or 0.75),
                size_mult=size_mult * (size_pct / 100.0),
                max_notional_pct=100.0 / max(int(cfg.get("max_open_positions") or 5), 1) * 1.5,
            )
            if qty < 1:
                per_trade_capital = equity / max(int(cfg.get("max_open_positions") or 5), 1)
                qty, _ = compute_auto_trade_qty(entry, per_trade_capital, size_pct * size_mult, risk_qty)
            if qty < 1:
                qty = position_qty(equity, entry, stoploss, float(cfg.get("risk_pct") or 0.75))
            if qty < 1:
                result["skipped"].append(f"{symbol}: unable to size order")
                continue

            df = frame_cache.get(symbol)
            symbol_closes = df["close"].astype(float) if df is not None and "close" in df.columns else None
            for s, cdf in frame_cache.items():
                if s not in close_lookup and "close" in cdf.columns:
                    close_lookup[s] = cdf["close"].astype(float)

            checklist = validate_pre_buy(
                symbol=symbol,
                entry=entry,
                stoploss=stoploss,
                qty=qty,
                score=score,
                config=cfg,
                state=state,
                regime=regime,
                rs=rs,
                setup_age_bars=setup_age,
                symbol_closes=symbol_closes,
                close_lookup=close_lookup,
                price_lookup=price_lookup,
                ai_ok=ai_ok,
                ai_error=ai_error,
            )
            if not checklist["approved"]:
                result["skipped"].append(f"{symbol}: {','.join(checklist['reasons'])}")
                result["rejections"].append({"symbol": symbol, "reasons": checklist["reasons"], "checks": checklist["checks"]})
                logger.info("swing_desk_reject user=%s symbol=%s reasons=%s", self.user_id, symbol, checklist["reasons"])
                continue

            # Idempotency: skip if same cycle already recorded this symbol
            recent = state.get("trade_history") or []
            if any(t.get("cycle_id") == cycle_id and t.get("symbol") == symbol and t.get("side") == "BUY" for t in recent):
                result["skipped"].append(f"{symbol}: duplicate_cycle")
                continue

            entry_idx = int(meta.get("entry_idx") or 0)
            payload = OrderCreateRequest(
                symbol=symbol,
                symboltoken=str(signal.get("token")) if signal.get("token") else None,
                exchange="NSE",
                side=side,
                qty=qty,
                order_type="MARKET",
                price=entry,
                stoploss=stoploss,
                product="DELIVERY",
            )

            try:
                paper = self._paper_blocks_live_orders()
                if paper:
                    order = self._paper_open(
                        state,
                        symbol=symbol,
                        qty=qty,
                        mark=entry,
                        stoploss=stoploss,
                        target=float((signal.get("targets") or [entry * 1.08])[0]),
                        strategy=code,
                    )
                    if not order.get("ok"):
                        result["skipped"].append(f"{symbol}: paper fill failed — live order not sent")
                        continue
                    entry = float(order["entry"])
                else:
                    order = await OrderExecutor(self.db, self.user_id).place_order(payload)
                position = self._build_position_record(
                    symbol=symbol,
                    token=signal.get("token"),
                    side=side,
                    qty=qty,
                    entry=entry,
                    stoploss=stoploss,
                    target=float((signal.get("targets") or [entry * 1.08])[0]),
                    strategy_code=code,
                    strategy_id=signal.get("strategy_name"),
                    entry_idx=entry_idx,
                    meta={
                        **meta,
                        "regime": regime,
                        "quality_score": score,
                        "rs": rs,
                        "heat_at_entry": state.get("heat"),
                        "cycle_id": cycle_id,
                        "score_components": meta.get("score_components"),
                    },
                    order=order,
                )
                state.setdefault("active_positions", []).append(position)
                open_symbols.add(symbol)
                price_lookup[symbol] = entry
                state["trades_today"] = int(state.get("trades_today") or 0) + 1
                result["executed_entries"].append(
                    {
                        "symbol": symbol,
                        "qty": qty,
                        "entry": entry,
                        "mode": trading_mode,
                        "strategy": code,
                        "score": score,
                        "regime": regime,
                        "cycle_id": cycle_id,
                    }
                )
                logger.info(
                    "swing_desk_entry user=%s symbol=%s qty=%s score=%s regime=%s strategy=%s",
                    self.user_id,
                    symbol,
                    qty,
                    score,
                    regime,
                    code,
                )
            except OrderRejectedError as exc:
                result["errors"].append(f"{symbol}: {exc}")
            except Exception as exc:
                logger.exception("Swing auto entry failed for %s", symbol)
                result["errors"].append(f"{symbol}: {exc}")

        state["last_run_at"] = datetime.now(timezone.utc).isoformat()
        state["last_error"] = result["errors"][-1] if result["errors"] else None
        state["last_rejections"] = (result.get("rejections") or [])[-30:]
        self._save_state(state)
        return result

    def _build_position_record(
        self,
        *,
        symbol: str,
        token,
        side: str,
        qty: int,
        entry: float,
        stoploss: float,
        target: float,
        strategy_code: str,
        strategy_id,
        entry_idx: int,
        meta: dict,
        order: dict,
    ) -> dict[str, Any]:
        swing_meta = {
            "max_hold_days": int(meta.get("max_hold_days") or 60),
            "trailing_pct": meta.get("trailing_pct"),
            "use_chandelier": bool(meta.get("use_chandelier")),
            "chandelier_atr_mult": float(meta.get("chandelier_atr_mult") or 3.0),
        }
        try:
            strategy = get_strategy(strategy_code=strategy_code)
            swing_meta["max_hold_days"] = int(meta.get("max_hold_days") or strategy.max_hold_days)
        except ValueError:
            pass

        attribution = {
            "regime": meta.get("regime"),
            "quality_score": meta.get("quality_score"),
            "rs": meta.get("rs"),
            "score_components": meta.get("score_components"),
            "heat_at_entry": meta.get("heat_at_entry"),
            "cycle_id": meta.get("cycle_id"),
            "strategy_code": strategy_code,
        }

        return {
            "symbol": symbol,
            "token": token,
            "side": side,
            "qty": qty,
            "entry": entry,
            "entry_price": entry,
            "stoploss": stoploss,
            "initial_stop": stoploss,
            "target": target,
            "peak_close": entry,
            "mark": entry,
            "strategy_code": strategy_code,
            "strategy_id": strategy_id,
            "entry_idx": entry_idx,
            "entry_time": datetime.now(timezone.utc).isoformat(),
            "order_id": order.get("broker_order_id") or order.get("order_id") or order.get("id"),
            "attribution": attribution,
            "days_held": 0,
            "execution_mode": "paper" if order.get("fill_source") == "paper_live_price" else "live",
            "paper_charges": order.get("charges"),
            **swing_meta,
        }

    def _collect_signals(
        self,
        cfg: dict[str, Any],
        provider: AngelOneSwingDataProvider,
        nifty_df: pd.DataFrame | None,
    ) -> tuple[list[dict], list[dict], dict[str, pd.DataFrame]]:
        scrip = ScripMasterService(self.redis)
        if not scrip.ensure_loaded():
            return [], [], {}

        engine = SwingEngine(provider, config=cfg)
        mode = cfg.get("strategy_mode", "ai")
        if mode == "manual":
            code = cfg.get("manual_strategy_code") or "SWING-EMA"
            raw_signals = engine.evaluate(limit=int(cfg.get("top_picks") or 10), strategy_filter=code)
        else:
            raw_signals = engine.evaluate(limit=int(cfg.get("top_picks") or 10) * 2)

        score_min = float(cfg.get("score_min") or 75)
        scored: list[tuple[float, dict]] = []
        candidates: list[dict] = []
        frame_cache: dict[str, pd.DataFrame] = {}

        for sig in raw_signals:
            sig_dict = sig.to_dict() if hasattr(sig, "to_dict") else sig
            token = sig_dict.get("token")
            symbol = sig_dict.get("symbol")
            if not token or not symbol:
                continue
            df = provider.build_daily_frame(token, symbol, days=260)
            if len(df) < WARMUP_BARS:
                continue
            enriched = enrich_swing_frame(df)
            frame_cache[symbol] = enriched
            idx = len(enriched) - 1
            code = sig_dict.get("metadata", {}).get("strategy_code") or cfg.get("manual_strategy_code") or "SWING-EMA"

            detail = score_candidate(
                enriched,
                code,
                nifty_df=nifty_df,
                rs_lookback=int(cfg.get("rs_lookback") or 20),
                signal_present=True,
            )
            score = float(detail["score"])
            setup_age = 0
            try:
                strategy = get_strategy(strategy_code=code)
                preferred_rs = int(getattr(strategy, "preferred_rs_lookback", 0) or 0)
                if preferred_rs > 0 and nifty_df is not None:
                    detail = score_candidate(
                        enriched,
                        code,
                        nifty_df=nifty_df,
                        rs_lookback=preferred_rs,
                        signal_present=True,
                    )
                    score = float(detail["score"])
                # age = bars since signal first appeared looking backward
                for age in range(0, int(cfg.get("setup_max_age_bars") or 2) + 3):
                    check_idx = idx - age
                    if check_idx < 0:
                        break
                    if strategy.try_entry(enriched, check_idx, in_position=False):
                        setup_age = age
                    else:
                        break
                swing_sig = strategy.try_entry(enriched, idx, in_position=False)
                if swing_sig:
                    sig_dict.setdefault("metadata", {}).update(
                        {
                            "max_hold_days": swing_sig.max_hold_days,
                            "trailing_pct": swing_sig.trailing_pct,
                            "use_chandelier": swing_sig.use_chandelier,
                            "chandelier_atr_mult": swing_sig.chandelier_atr_mult,
                        }
                    )
                    # Prefer strategy ATR stop
                    sig_dict["stoploss"] = swing_sig.stoploss
                    sig_dict["entry"] = swing_sig.entry
            except ValueError:
                pass

            sig_dict.setdefault("metadata", {})
            sig_dict["metadata"].update(
                {
                    "entry_idx": idx,
                    "quality_score": score,
                    "score_components": detail.get("components"),
                    "rs": detail.get("rs"),
                    "setup_age_bars": setup_age,
                    "strategy_code": code,
                    "atr_pct": detail.get("atr_pct"),
                }
            )
            candidates.append(
                {
                    "symbol": symbol,
                    "strategy_code": code,
                    "score": score,
                    "components": detail.get("components"),
                    "rs": detail.get("rs"),
                    "setup_age_bars": setup_age,
                    "entry": sig_dict.get("entry"),
                    "stoploss": sig_dict.get("stoploss"),
                }
            )
            if score < score_min:
                continue
            scored.append((score, sig_dict))

        scored.sort(key=lambda item: item[0], reverse=True)
        candidates.sort(key=lambda c: c.get("score") or 0, reverse=True)
        limit = int(cfg.get("top_picks") or 10)
        return [s for _, s in scored[:limit]], candidates, frame_cache

    async def _process_exits(
        self,
        cfg: dict[str, Any],
        state: dict[str, Any],
        result: dict[str, Any],
        provider: AngelOneSwingDataProvider | None = None,
    ) -> None:
        positions = list(state.get("active_positions") or [])
        if not positions:
            return

        if provider is None:
            scrip = ScripMasterService(self.redis)
            provider = AngelOneSwingDataProvider(
                MarketRedisBus(self.settings.REDIS_URL),
                scrip,
                self.db,
                self.user_id,
            )

        ai_engine = None
        if cfg.get("strategy_mode") == "ai":
            try:
                ai_engine = self._build_ai_engine()
            except Exception:
                logger.exception("Swing AI engine failed on exits — continuing with deterministic exits")

        remaining = []
        for pos in positions:
            symbol = pos["symbol"]
            token = pos.get("token")
            df = provider.build_daily_frame(str(token), symbol, days=260)
            if len(df) < WARMUP_BARS:
                remaining.append(pos)
                continue

            enriched = enrich_swing_frame(df)
            idx = len(enriched) - 1
            row = enriched.iloc[idx]
            pos["mark"] = float(row["close"])
            exit_price = None
            exit_reason = ""
            code = pos.get("strategy_code") or "SWING-EMA"
            pos.setdefault("initial_stop", pos.get("stoploss"))

            try:
                strategy = get_strategy(strategy_code=code)
                dynamic_on = bool(cfg.get("dynamic_trailing_enabled"))
                position_state = {
                    "entry_price": float(pos.get("entry_price") or pos["entry"]),
                    "stoploss": float(pos["stoploss"]),
                    "initial_stop": float(pos.get("initial_stop") or pos["stoploss"]),
                    "entry_idx": int(pos.get("entry_idx") or 0),
                    "max_hold_days": int(pos.get("max_hold_days") or 60),
                    "trailing_pct": None if dynamic_on else pos.get("trailing_pct"),
                    "use_chandelier": False if dynamic_on else bool(pos.get("use_chandelier")),
                    "chandelier_atr_mult": float(pos.get("chandelier_atr_mult") or 3.0),
                    "peak_close": float(pos.get("peak_close") or pos["entry"]),
                }
                hit = strategy.try_exit(position_state, enriched, idx)
                trail_cfg = cfg.get("dynamic_trailing") or {}
                if hit and dynamic_on and trail_cfg.get("fixed_target_enabled") is False and str(hit[1]).startswith("target"):
                    hit = None
                if hit:
                    exit_price, exit_reason = hit
                    pos["stoploss"] = position_state["stoploss"]
                    pos["peak_close"] = position_state.get("peak_close", pos.get("peak_close"))
                else:
                    pos["stoploss"] = position_state["stoploss"]
                    pos["peak_close"] = position_state.get("peak_close", pos.get("peak_close"))
                if exit_price is None and dynamic_on:
                    trailed = update_equity_trail(
                        pos,
                        price=float(row["close"]),
                        high=float(row.get("high") or row["close"]),
                        low=float(row.get("low") or row["close"]),
                        open_price=float(row.get("open") or row["close"]),
                        config=trail_cfg,
                        features=row_features(row),
                        atr=row_atr(row),
                        stale=float(row["close"] or 0) <= 0,
                    )
                    pos.update(trailed["trade"])
                    if trailed.get("exit") and trailed.get("fill"):
                        exit_price = float(trailed["fill"])
                        exit_reason = str(trailed.get("reason") or "dynamic_trail_sl")
            except ValueError:
                pass

            if exit_price is None and ai_engine and cfg.get("strategy_mode") == "ai":
                from trading_shared.ai.trade_reasoning import evaluate_dynamic_exit

                try:
                    ltp = float(row["close"])
                    entry = float(pos.get("entry_price") or pos["entry"])
                    dynamic = evaluate_dynamic_exit(
                        engine="swing",
                        side=pos.get("side", "BUY"),
                        entry=entry,
                        stop=float(pos["stoploss"]),
                        target=float(pos.get("target")) if pos.get("target") else None,
                        strategy=code,
                        current=ltp,
                        candles=enriched.tail(30),
                        bars_held=int(pos.get("days_held") or 0),
                        max_hold_days=int(pos.get("max_hold_days") or 60),
                    )
                    if dynamic.get("should_exit"):
                        exit_price = ltp
                        exit_reason = "dynamic_exit"
                    elif dynamic.get("should_tighten") and dynamic.get("revised_stop"):
                        pos["stoploss"] = dynamic["revised_stop"]
                        remaining.append(pos)
                        continue
                    else:
                        pnl_pct = ((ltp - entry) / entry * 100) if entry else 0
                        fake_signal = {"symbol": symbol, "engine": "swing", "side": pos.get("side", "BUY")}
                        decision = ai_engine.evaluate_signal(
                            fake_signal, has_open_position=True, position_pnl_pct=pnl_pct
                        )
                        if decision.action.value == "exit":
                            exit_price = ltp
                            exit_reason = "ai_exit"
                except Exception:
                    logger.exception("Swing AI exit failed for %s — keeping deterministic path", symbol)

            if exit_price is None:
                remaining.append(pos)
                continue

            try:
                paper = self._paper_blocks_live_orders() or str(pos.get("execution_mode") or "") == "paper"
                if paper:
                    closed_fill = self._paper_close(pos, mark=float(exit_price), reason=exit_reason)
                    if not closed_fill.get("ok"):
                        result["errors"].append(f"Exit {symbol}: paper fill failed — live exit not sent")
                        remaining.append(pos)
                        continue
                    exit_price = float(closed_fill["exit"])
                    pnl = float(closed_fill["net_pnl"])
                else:
                    payload = OrderCreateRequest(
                        symbol=symbol,
                        symboltoken=str(token) if token else None,
                        exchange="NSE",
                        side="SELL",
                        qty=int(pos["qty"]),
                        order_type="MARKET",
                        price=exit_price,
                        product="DELIVERY",
                    )
                    await OrderExecutor(self.db, self.user_id).place_order(payload, is_closing_order=True)
                    pnl = (exit_price - float(pos.get("entry_price") or pos["entry"])) * int(pos["qty"])
                state["daily_pnl"] = round(float(state.get("daily_pnl") or 0) + pnl, 2)
                if paper:
                    state["paper_realized_pnl"] = round(float(state.get("paper_realized_pnl") or 0) + pnl, 2)
                closed = {
                    **pos,
                    "exit": exit_price,
                    "exit_time": datetime.now(timezone.utc).isoformat(),
                    "exit_reason": exit_reason,
                    "pnl": round(pnl, 2),
                    "attribution": {
                        **(pos.get("attribution") or {}),
                        "exit_reason": exit_reason,
                        "exit_regime": state.get("regime"),
                    },
                }
                state.setdefault("trade_history", []).append(closed)
                state["trade_history"] = state["trade_history"][-100:]
                result["executed_exits"].append({"symbol": symbol, "pnl": round(pnl, 2), "reason": exit_reason})
                logger.info(
                    "swing_desk_exit user=%s symbol=%s pnl=%s reason=%s",
                    self.user_id,
                    symbol,
                    round(pnl, 2),
                    exit_reason,
                )
            except Exception as exc:
                logger.exception("Swing exit failed for %s", symbol)
                result["errors"].append(f"Exit {symbol}: {exc}")
                remaining.append(pos)

        state["active_positions"] = remaining

    def _paper_open(self, state, *, symbol, qty, mark, stoploss, target, strategy) -> dict[str, Any]:
        engine = PaperTradingEngine(self.db, self.user_id)
        realized = float(state.get("paper_realized_pnl") or 0)
        if float(qty) * float(mark) > engine.available_capital(realized):
            return {"ok": False, "reason": "paper capital"}
        try:
            return engine.open_long(
                instrument="swing",
                strategy_name=strategy,
                symbol=symbol,
                exchange="NSE",
                quantity=int(qty),
                mark=float(mark),
                stop_loss=float(stoploss),
                target=float(target),
            )
        except Exception:
            logger.exception("Swing paper entry failed for %s", symbol)
            return {"ok": False}

    def _paper_close(self, pos: dict[str, Any], *, mark: float, reason: str) -> dict[str, Any]:
        engine = PaperTradingEngine(self.db, self.user_id)
        try:
            return engine.close_long(
                order_id=str(pos.get("order_id") or ""),
                instrument="swing",
                strategy_name=str(pos.get("strategy_code") or "swing"),
                symbol=str(pos.get("symbol") or ""),
                quantity=int(pos.get("qty") or 0),
                entry=float(pos.get("entry_price") or pos.get("entry") or 0),
                mark=float(mark),
                entry_charges=float(pos.get("paper_charges") or 0),
                reason=reason,
            )
        except Exception:
            logger.exception("Swing paper exit failed for %s", pos.get("symbol"))
            return {"ok": False}


def run_swing_desk_auto_sync(db: Session, user_id: int) -> dict:
    service = SwingDeskService(db, user_id)
    return asyncio.run(service.run_auto_cycle())


def iter_auto_enabled_users(redis_url: str) -> list[int]:
    client = redis.from_url(redis_url, decode_responses=True)
    users = []
    for key in client.scan_iter(f"{REDIS_CONFIG_PREFIX}:*"):
        uid = int(key.rsplit(":", 1)[-1])
        raw = client.get(key)
        if raw and json.loads(raw).get("auto_trading_enabled"):
            users.append(uid)
    return users
